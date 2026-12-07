"""SSRF & DNS-rebinding hardened integration diagnostic checks for /console/ (ADR-034).

Explicitly distinguishes verification depth to prevent false-ready status:
- UNCONFIGURED: required config or secret missing
- BLOCKED: blocked by SSRF, port allowlist, or credential host-binding policy
- CONFIG_PRESENT: local config & secrets exist, remote probe not passed
- ENDPOINT_REACHABLE: remote endpoint & TLS certificate reachable, credentials/workflow unverified
- CREDENTIAL_VERIFIED: remote API accepted credentials; browser/end-to-end flow still separate
- FUNCTIONAL_VERIFIED: real end-to-end delivery/check succeeded
"""

from __future__ import annotations

import json
import smtplib
import urllib.error
import urllib.parse

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.urls import reverse

from apps.accounts.models import User
from apps.media.models import Asset
from apps.media.storage import media_storage
from apps.siteconfig.models import ChangeLog
from apps.siteconfig.runtime import (
    STATE_MISCONFIGURED,
    effective_oauth_providers,
    effective_smtp_config,
    effective_turnstile_config,
)
from apps.siteconfig.secrets import get_secret_raw_for_integration, inspect_secret
from common.net_safety import (
    ALLOWED_HTTPS_PORTS,
    ALLOWED_SMTP_PORTS,
    PinnedSMTPEmailBackend,
    pinned_https_request,
    validate_outbound_target,
)

TURNSTILE_OFFICIAL_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
OAUTH_DISCOVERY_ENDPOINTS = {
    "google": "https://accounts.google.com/.well-known/openid-configuration",
    "github": "https://api.github.com/meta",
}

LEVEL_UNCONFIGURED = "UNCONFIGURED"
LEVEL_BLOCKED = "BLOCKED"
LEVEL_CONFIG_PRESENT = "CONFIG_PRESENT"
LEVEL_ENDPOINT_REACHABLE = "ENDPOINT_REACHABLE"
LEVEL_CREDENTIAL_VERIFIED = "CREDENTIAL_VERIFIED"
LEVEL_FUNCTIONAL_VERIFIED = "FUNCTIONAL_VERIFIED"

LEVEL_LABELS = {
    LEVEL_UNCONFIGURED: "尚未配置",
    LEVEL_BLOCKED: "已被安全策略拦截",
    LEVEL_CONFIG_PRESENT: "已填写，尚未验证",
    LEVEL_ENDPOINT_REACHABLE: "服务地址可以正常连接",
    LEVEL_CREDENTIAL_VERIFIED: "密钥验证通过",
    LEVEL_FUNCTIONAL_VERIFIED: "功能测试成功",
}


def _diag(
    *,
    ok: bool,
    level: str,
    summary: str,
    limitation: str = "",
    **extra,
) -> dict:
    return {
        "ok": ok,
        "level": level,
        "level_label": LEVEL_LABELS.get(level, level),
        "summary": summary,
        "limitation": limitation,
        **extra,
    }


def run_smtp_diagnostic(*, actor: User) -> dict:
    smtp_cfg = effective_smtp_config()
    if not smtp_cfg.host:
        return _diag(
            ok=False,
            level=LEVEL_UNCONFIGURED,
            summary="未配置 SMTP 主机地址。",
        )
    if smtp_cfg.status == STATE_MISCONFIGURED or not smtp_cfg.credential_authorized:
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_smtp",
            old_values={},
            new_values={
                "ok": False,
                "level": LEVEL_BLOCKED,
                "host": smtp_cfg.host,
                "reason": smtp_cfg.reason,
            },
            reason="SMTP 诊断被凭证主机绑定或配置策略拦截",
        )
        return _diag(
            ok=False,
            level=LEVEL_BLOCKED,
            summary=(
                smtp_cfg.reason
                or "当前邮件服务器地址未在服务器安全允许列表中，已拦截本次测试。"
            ),
        )

    ok, err, resolved_ip = validate_outbound_target(
        smtp_cfg.host, int(smtp_cfg.port), allowed_ports=ALLOWED_SMTP_PORTS
    )
    if not ok or not resolved_ip:
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_smtp",
            old_values={},
            new_values={"ok": False, "level": LEVEL_BLOCKED, "reason": err},
            reason="SMTP 诊断被 SSRF/端口安全规则拦截",
        )
        return _diag(ok=False, level=LEVEL_BLOCKED, summary=err)

    recipient = (actor.email or "").strip()
    if not recipient:
        return _diag(
            ok=False,
            level=LEVEL_UNCONFIGURED,
            summary="当前管理员账号未配置邮箱地址。",
        )

    password = get_secret_raw_for_integration(
        "SMTP_PASSWORD", setting_name="EMAIL_HOST_PASSWORD"
    )
    backend_path = getattr(settings, "EMAIL_BACKEND", "") or ""
    uses_real_smtp = backend_path.endswith(".smtp.EmailBackend")
    try:
        if uses_real_smtp:
            conn = PinnedSMTPEmailBackend(
                host=smtp_cfg.host,
                pinned_ip=resolved_ip,
                port=int(smtp_cfg.port),
                username=smtp_cfg.user,
                password=password if smtp_cfg.credential_authorized else "",
                use_tls=smtp_cfg.use_tls,
                use_ssl=smtp_cfg.use_ssl,
                timeout=5,
            )
        else:
            conn = get_connection(
                host=smtp_cfg.host,
                port=int(smtp_cfg.port),
                username=smtp_cfg.user,
                password=password if smtp_cfg.credential_authorized else "",
                use_tls=smtp_cfg.use_tls,
                use_ssl=smtp_cfg.use_ssl,
                timeout=5,
            )
        msg = EmailMultiAlternatives(
            subject="ByteMoot 超级后台 SMTP 连通性测试",
            body=(
                f"此测试邮件由 ByteMoot Console 发送给当前管理员 {actor.username}。\n"
                f"主机：{smtp_cfg.host}:{smtp_cfg.port}（Pinned IP={resolved_ip}, "
                f"TLS={smtp_cfg.use_tls}, SSL={smtp_cfg.use_ssl}）。"
            ),
            from_email=smtp_cfg.from_email,
            to=[recipient],
            connection=conn,
        )
        sent = msg.send()
    except smtplib.SMTPAuthenticationError as exc:
        safe_err = type(exc).__name__
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_smtp",
            old_values={},
            new_values={
                "ok": False,
                "level": LEVEL_ENDPOINT_REACHABLE,
                "host": smtp_cfg.host,
                "error": safe_err,
            },
            reason="SMTP 主机可达但凭证认证失败（已脱敏）",
        )
        return _diag(
            ok=False,
            level=LEVEL_ENDPOINT_REACHABLE,
            summary=f"邮件服务器可以连接，但账号或密码验证未通过（错误类型：{safe_err}）。",
            limitation="请检查发信账号与服务器安全配置中的邮件服务密码是否匹配。",
        )
    except Exception as exc:
        safe_err = type(exc).__name__
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_smtp",
            old_values={},
            new_values={
                "ok": False,
                "level": LEVEL_CONFIG_PRESENT,
                "host": smtp_cfg.host,
                "error": safe_err,
            },
            reason="邮件服务测试发送失败（敏感凭据已脱敏）",
        )
        return _diag(
            ok=False,
            level=LEVEL_CONFIG_PRESENT,
            summary=f"无法连接到邮件服务器或加密连接失败（错误类型：{safe_err}）。",
        )

    level = LEVEL_FUNCTIONAL_VERIFIED if sent == 1 else LEVEL_ENDPOINT_REACHABLE
    ChangeLog.objects.create(
        actor=actor,
        subject="diagnostic_smtp",
        old_values={},
        new_values={
            "ok": sent == 1,
            "level": level,
            "host": smtp_cfg.host,
            "port": smtp_cfg.port,
            "resolved_ip": resolved_ip,
        },
        reason="管理员发送测试邮件至自身管理员邮箱",
    )
    if sent == 1:
        return _diag(
            ok=True,
            level=LEVEL_FUNCTIONAL_VERIFIED,
            summary=f"已成功发送测试邮件到您的管理员邮箱 {recipient}。",
            limitation=(
                "邮件服务器已接收这封测试邮件；"
                "是否进入收件箱还请在目标邮箱核实域名发信信誉与拦截情况。"
            ),
            resolved_ip=resolved_ip,
        )
    return _diag(
        ok=False,
        level=LEVEL_ENDPOINT_REACHABLE,
        summary="邮件服务器已建立连接，但未能确认接收测试邮件。",
    )


def run_turnstile_diagnostic(*, actor: User) -> dict:
    cfg = effective_turnstile_config()
    if not cfg.secret_ready or not cfg.site_key:
        return _diag(
            ok=False,
            level=LEVEL_UNCONFIGURED,
            summary=f"Cloudflare 人机验证尚未完成配置：{cfg.reason}",
        )
    verify_url = (
        getattr(settings, "TURNSTILE_VERIFY_URL", TURNSTILE_OFFICIAL_VERIFY_URL)
        or TURNSTILE_OFFICIAL_VERIFY_URL
    )
    secret = get_secret_raw_for_integration(
        "TURNSTILE_SECRET_KEY", setting_name="TURNSTILE_SECRET_KEY"
    )
    payload = urllib.parse.urlencode(
        {"secret": secret, "response": "bytemoot-diagnostic-probe"}
    ).encode("utf-8")
    try:
        http_status, raw_body, resolved_ip = pinned_https_request(
            verify_url,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
            timeout=5,
            allowed_ports=ALLOWED_HTTPS_PORTS,
        )
        body = json.loads(raw_body.decode("utf-8"))
    except PermissionError as exc:
        return _diag(ok=False, level=LEVEL_BLOCKED, summary=str(exc))
    except (OSError, TimeoutError, urllib.error.URLError, ValueError) as exc:
        return _diag(
            ok=False,
            level=LEVEL_CONFIG_PRESENT,
            summary=(
                "本地配置已填写，但无法连接到 Cloudflare 验证服务器"
                f"（错误类型：{type(exc).__name__}）。"
            ),
        )

    if (
        http_status < 200
        or http_status >= 300
        or not isinstance(body, dict)
        or "success" not in body
    ):
        return _diag(
            ok=False,
            level=LEVEL_ENDPOINT_REACHABLE,
            summary="Cloudflare 验证服务器可以连接，但返回的数据格式异常。",
        )

    error_codes = set(body.get("error-codes") or [])
    if "invalid-input-secret" in error_codes or "missing-input-secret" in error_codes:
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_turnstile",
            old_values={},
            new_values={"ok": False, "level": LEVEL_ENDPOINT_REACHABLE, "secret_valid": False},
            reason="Cloudflare 人机验证服务可连接，但密钥校验无效",
        )
        return _diag(
            ok=False,
            level=LEVEL_ENDPOINT_REACHABLE,
            summary="Cloudflare 验证服务地址可以正常连接，但服务端人机验证密钥被拒绝。",
            limitation="请核对服务器安全配置中的 Cloudflare 人机验证密钥是否正确。",
            resolved_ip=resolved_ip,
        )

    ChangeLog.objects.create(
        actor=actor,
        subject="diagnostic_turnstile",
        old_values={},
        new_values={
            "ok": True,
            "level": LEVEL_CREDENTIAL_VERIFIED,
            "status": cfg.status,
            "resolved_ip": resolved_ip,
        },
        reason="管理员测试 Cloudflare 人机验证连通性与密钥有效性",
    )
    return _diag(
        ok=True,
        level=LEVEL_CREDENTIAL_VERIFIED,
        summary="Cloudflare 验证服务地址可以正常连接，且服务端密钥已被认可。",
        limitation="前端站点公钥与绑定域名是否匹配，仍需在真实登录或注册页面完成一次人机验证确认。",
        resolved_ip=resolved_ip,
    )


def run_oauth_diagnostic(*, actor: User, provider: str, request) -> dict:
    if provider not in OAUTH_DISCOVERY_ENDPOINTS:
        return _diag(ok=False, level=LEVEL_UNCONFIGURED, summary="未知的第三方登录方式。")
    providers = effective_oauth_providers()
    sec = inspect_secret(
        f"{provider.upper()}_OAUTH_CLIENT_SECRET", category="INTEGRATION", label=provider
    )
    callback_url = request.build_absolute_uri(reverse(f"{provider}_callback"))
    is_active = provider in providers
    auto_signup_off = not bool(getattr(settings, "SOCIALACCOUNT_AUTO_SIGNUP", True))
    config_ok = is_active and sec.present and auto_signup_off

    if not config_ok:
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_oauth",
            old_values={},
            new_values={
                "provider": provider,
                "level": LEVEL_UNCONFIGURED,
                "auto_signup_disabled": auto_signup_off,
            },
            reason=f"管理员检查 {provider.title()} 登录配置未就绪",
        )
        return _diag(
            ok=False,
            level=LEVEL_UNCONFIGURED,
            summary=(
                f"{provider.title()} 登录配置尚未就绪"
                f"（开关={'已启用' if is_active else '未启用'}，"
                f"服务器密钥={'已就绪' if sec.present else '未配置'}）；"
                f"请复制以下回调地址至平台配置：{callback_url}"
            ),
        )

    probe_url = OAUTH_DISCOVERY_ENDPOINTS[provider]
    try:
        status_code, _, resolved_ip = pinned_https_request(
            probe_url,
            headers={"User-Agent": "ByteMoot-Console-Diagnostic/1.0"},
            method="GET",
            timeout=5,
            allowed_ports=ALLOWED_HTTPS_PORTS,
        )
        reachable = 200 <= status_code < 300
    except PermissionError as exc:
        return _diag(ok=False, level=LEVEL_BLOCKED, summary=str(exc))
    except (OSError, TimeoutError, urllib.error.URLError, ValueError) as exc:
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_oauth",
            old_values={},
            new_values={
                "provider": provider,
                "level": LEVEL_CONFIG_PRESENT,
                "probe_error": type(exc).__name__,
            },
            reason=f"管理员检查 {provider.title()} 登录：本地配置完整但官方服务地址不可连接",
        )
        return _diag(
            ok=False,
            level=LEVEL_CONFIG_PRESENT,
            summary=(
                f"{provider.title()} 本地开关与账号隔离保护正常，但无法连接官方服务地址"
                f"（错误类型：{type(exc).__name__}）。"
            ),
            limitation="当前网络暂无法确认与第三方平台官方服务的连通性。",
        )

    if not reachable:
        return _diag(
            ok=False,
            level=LEVEL_CONFIG_PRESENT,
            summary=f"{provider.title()} 官方服务返回异常状态（HTTP {status_code}）。",
        )

    ChangeLog.objects.create(
        actor=actor,
        subject="diagnostic_oauth",
        old_values={},
        new_values={
            "provider": provider,
            "level": LEVEL_ENDPOINT_REACHABLE,
            "auto_signup_disabled": auto_signup_off,
            "resolved_ip": resolved_ip,
        },
        reason=f"管理员检查 {provider.title()} 登录配置、账号隔离与官方服务连通性",
    )
    return _diag(
        ok=True,
        level=LEVEL_ENDPOINT_REACHABLE,
        summary=(
            f"{provider.title()} 配置与账号安全隔离规则正常，且官方服务地址可以正常连接；"
            f"回调地址：{callback_url}"
        ),
        limitation=(
            "第三方应用 ID 与密钥是否正确、回调白名单是否匹配，"
            "需由管理员在登录页实际点击完成一次授权登录确认。"
        ),
        resolved_ip=resolved_ip,
    )


def run_storage_diagnostic(*, actor: User, min_age_hours: int = 24) -> dict:
    backend = getattr(settings, "MEDIA_STORAGE_BACKEND", "")
    is_r2 = backend.endswith("PrivateR2Storage")
    total_assets = Asset.objects.count()
    scanned = 0
    orphaned = 0
    truncated = False
    try:
        storage = media_storage()
        known = set(Asset.objects.values_list("storage_key", flat=True))
        for key, _ in storage.iter_objects():
            scanned += 1
            if key not in known:
                orphaned += 1
            if scanned >= 2000:
                truncated = True
                break
    except Exception as exc:
        return _diag(
            ok=False,
            level=LEVEL_CONFIG_PRESENT,
            summary=f"文件存储连接检查异常（错误类型：{type(exc).__name__}，密钥已隐藏保护）。",
            total_assets=total_assets,
            scanned=scanned,
            orphaned=orphaned,
            backend=backend,
        )

    level = LEVEL_CREDENTIAL_VERIFIED if is_r2 else LEVEL_FUNCTIONAL_VERIFIED
    ChangeLog.objects.create(
        actor=actor,
        subject="diagnostic_storage",
        old_values={},
        new_values={
            "ok": True,
            "level": level,
            "is_r2": is_r2,
            "scanned": scanned,
            "orphaned": orphaned,
            "truncated": truncated,
        },
        reason="管理员执行媒体存储与孤立文件只读检查",
    )
    suffix = "（本次最多检查 2000 个文件）" if truncated else ""
    if is_r2:
        summary = (
            f"Cloudflare R2 对象存储连接正常且读取密钥验证通过：在册文件 {total_assets} 个，"
            f"本次巡检 {scanned} 个，未关联冗余文件 {orphaned} 个{suffix}。"
        )
        limitation = (
            "本次仅验证了只读列表权限，尚未执行上传写入测试"
            "（请在用户资料页上传一次头像或附件确认写入权限正常）。"
        )
    else:
        summary = (
            f"当前正在使用服务器本地存储（未启用 Cloudflare R2）：在册文件 {total_assets} 个，"
            f"本次巡检本地文件 {scanned} 个，未关联冗余文件 {orphaned} 个{suffix}。"
        )
        limitation = (
            "如计划切换至 Cloudflare R2 云端对象存储，"
            "请在服务器配置中开启并填写存储密钥后重新测试。"
        )
    return _diag(
        ok=True,
        level=level,
        summary=summary,
        limitation=limitation,
        total_assets=total_assets,
        scanned=scanned,
        orphaned=orphaned,
        backend=backend,
    )
