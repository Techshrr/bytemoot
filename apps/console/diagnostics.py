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
    LEVEL_UNCONFIGURED: "未配置",
    LEVEL_BLOCKED: "安全策略拦截",
    LEVEL_CONFIG_PRESENT: "仅配置存在（未验证远端）",
    LEVEL_ENDPOINT_REACHABLE: "接口可达（凭证/业务未验证）",
    LEVEL_CREDENTIAL_VERIFIED: "凭证有效（待真实前台流程核验）",
    LEVEL_FUNCTIONAL_VERIFIED: "真实业务功能验证成功",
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
            summary=smtp_cfg.reason or "SMTP 主机未在部署层 SMTP_ALLOWED_HOSTS 授权列表中。",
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
            summary=f"SMTP 主机可达，但认证失败（{safe_err}，口令已保护未泄漏）。",
            limitation="请核对 SMTP_USER 与部署级 SMTP_PASSWORD。",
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
            reason="SMTP 测试发送失败（已脱敏）",
        )
        return _diag(
            ok=False,
            level=LEVEL_CONFIG_PRESENT,
            summary=f"SMTP 连接或 TLS 握手失败（{safe_err}，口令已保护未泄漏）。",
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
        reason="管理员执行 SMTP Pinned-IP 测试邮件发往自身邮箱",
    )
    if sent == 1:
        return _diag(
            ok=True,
            level=LEVEL_FUNCTIONAL_VERIFIED,
            summary=f"已通过 Pinned IP（{resolved_ip}）与 TLS 校验向 {recipient} 发送测试邮件。",
            limitation=(
                "服务器端已受理该测试邮件；"
                "最终送达与反垃圾评分请在目标邮箱核实 SPF/DKIM/DMARC。"
            ),
            resolved_ip=resolved_ip,
        )
    return _diag(
        ok=False,
        level=LEVEL_ENDPOINT_REACHABLE,
        summary="SMTP 连接成功但服务器未确认接收邮件。",
    )


def run_turnstile_diagnostic(*, actor: User) -> dict:
    cfg = effective_turnstile_config()
    if not cfg.secret_ready or not cfg.site_key:
        return _diag(
            ok=False,
            level=LEVEL_UNCONFIGURED,
            summary=f"Turnstile 当前配置状态为 {cfg.status}：{cfg.reason}",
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
            summary=f"本地配置存在，但 Siteverify 接口不可达（{type(exc).__name__}）。",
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
            summary="Siteverify 端点可达但返回格式异常。",
        )

    error_codes = set(body.get("error-codes") or [])
    if "invalid-input-secret" in error_codes or "missing-input-secret" in error_codes:
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_turnstile",
            old_values={},
            new_values={"ok": False, "level": LEVEL_ENDPOINT_REACHABLE, "secret_valid": False},
            reason="Turnstile Siteverify 可达但部署 Secret 校验无效",
        )
        return _diag(
            ok=False,
            level=LEVEL_ENDPOINT_REACHABLE,
            summary="Cloudflare Siteverify 接口可达，但 TURNSTILE_SECRET_KEY 被远端判定为无效。",
            limitation="请核对部署层 SecretProvider 中的 TURNSTILE_SECRET_KEY。",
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
        reason="管理员测试 Turnstile Siteverify 连通性与 Secret 有效性",
    )
    return _diag(
        ok=True,
        level=LEVEL_CREDENTIAL_VERIFIED,
        summary="Cloudflare Siteverify 接口可达且部署 Secret 已被受理（未触发 secret 错误码）。",
        limitation="前端 Site Key 与域名白名单绑定需在真实浏览器登录/注册页完成一次人机校验确认。",
        resolved_ip=resolved_ip,
    )


def run_oauth_diagnostic(*, actor: User, provider: str, request) -> dict:
    if provider not in OAUTH_DISCOVERY_ENDPOINTS:
        return _diag(ok=False, level=LEVEL_UNCONFIGURED, summary="未知 OAuth 提供商。")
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
            reason=f"管理员检查 {provider} OAuth 配置未就绪",
        )
        return _diag(
            ok=False,
            level=LEVEL_UNCONFIGURED,
            summary=(
                f"{provider.title()} 本地配置未就绪（启用={is_active}，Secret={sec.present}，"
                f"禁自动注册={auto_signup_off}），回调地址：{callback_url}"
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
            reason=f"管理员检查 {provider} OAuth：本地配置完整但远端端点不可达",
        )
        return _diag(
            ok=False,
            level=LEVEL_CONFIG_PRESENT,
            summary=(
                f"{provider.title()} 本地配置与 S0 隔离规则完整，但远端官方端点不可达"
                f"（{type(exc).__name__}）。"
            ),
            limitation="无法确认出站网络与远端 OAuth 端点连通性。",
        )

    if not reachable:
        return _diag(
            ok=False,
            level=LEVEL_CONFIG_PRESENT,
            summary=f"{provider.title()} 远端端点返回非 2xx 状态码。",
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
        reason=f"管理员检查 {provider} OAuth 本地配置、S0 隔离与官方端点可达性",
    )
    return _diag(
        ok=True,
        level=LEVEL_ENDPOINT_REACHABLE,
        summary=(
            f"{provider.title()} 本地配置完整、S0 防自动合号/注册已锁定，且官方端点 TLS 可达；"
            f"回调地址：{callback_url}"
        ),
        limitation=(
            "OAuth Client ID / Client Secret 真实有效性及回调白名单匹配无法通过静态探测确认，"
            "须在真实浏览器完成一次完整授权回调流程验证。"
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
            summary=f"存储后端检测异常（{type(exc).__name__}，凭据已保护）。",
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
        reason="管理员执行媒体存储与孤立对象只读检查",
    )
    suffix = "（已达 2000 条安全扫描上限）" if truncated else ""
    if is_r2:
        summary = (
            f"Cloudflare R2 存储后端连通且 ListObjects 签权读验证通过：登记资产 {total_assets} 个，"
            f"本次巡检对象 {scanned} 个，未关联孤立对象 {orphaned} 个{suffix}。"
        )
        limitation=(
            "本次为只读对象列表验证，未执行测试文件上传写入"
            "（请通过实际头像/附件上传链路验收写入权限）。"
        )
    else:
        summary = (
            f"当前启用本地私有存储（未启用 Cloudflare R2）：登记资产 {total_assets} 个，"
            f"本次巡检本地对象 {scanned} 个，未关联孤立对象 {orphaned} 个{suffix}。"
        )
        limitation = (
            "若生产计划使用 Cloudflare R2，"
            "需在部署层切换 MEDIA_STORAGE_BACKEND 并配置 R2 凭据后重测。"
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
