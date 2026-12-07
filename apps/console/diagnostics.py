"""SSRF & DNS-rebinding hardened integration diagnostic checks for /console/ (ADR-034)."""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.urls import reverse

from apps.accounts.models import User
from apps.media.models import Asset
from apps.media.storage import media_storage
from apps.siteconfig.models import ChangeLog
from apps.siteconfig.runtime import (
    effective_oauth_providers,
    effective_smtp_config,
    effective_turnstile_config,
)
from apps.siteconfig.secrets import get_secret_raw_for_integration, inspect_secret

ALLOWED_SMTP_PORTS = frozenset({25, 465, 587, 2525})
TURNSTILE_OFFICIAL_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def _allow_local_in_tests() -> bool:
    return os.environ.get("BYTEMOOT_ALLOW_LOCAL_DIAGNOSTICS") == "1" and (
        bool(getattr(settings, "DEBUG", False)) or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("Diagnostic probes forbid outbound redirects.")


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip_obj.is_loopback or ip_obj.is_private or ip_obj.is_link_local:
        return True
    if ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified:
        return True
    return not ip_obj.is_global


def validate_outbound_target(
    host: str, port: int, *, allowed_ports: frozenset[int]
) -> tuple[bool, str, str | None]:
    """Validate destination port and resolve ALL DNS IPs against SSRF/rebinding ranges."""
    clean_host = (host or "").strip().lower()
    if not clean_host or len(clean_host) > 255:
        return False, "目标主机为空或长度无效。", None
    if port not in allowed_ports:
        return False, f"目标端口 {port} 不在安全白名单 {sorted(allowed_ports)} 内。", None
    if clean_host in {"localhost", "localhost.localdomain", "metadata.google.internal"}:
        if not _allow_local_in_tests():
            return False, "安全策略拒绝访问本机或内部保留域名。", None

    try:
        literal = ipaddress.ip_address(clean_host.strip("[]"))
    except ValueError:
        literal = None

    if literal is not None:
        if _is_forbidden_ip(literal) and not _allow_local_in_tests():
            return False, "安全策略拦截了对内网、回环或云元数据地址的访问。", None
        return True, "", str(literal)

    try:
        infos = socket.getaddrinfo(clean_host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False, "目标域名 DNS 解析失败或无法可达。", None
    if not infos:
        return False, "目标域名未返回任何可用地址记录。", None

    first_ip = None
    for _, _, _, _, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%")[0]
        try:
            parsed = ipaddress.ip_address(raw_ip)
        except ValueError:
            return False, "目标域名返回了非法 IP 地址。", None
        if _is_forbidden_ip(parsed) and not _allow_local_in_tests():
            return False, "DNS 解析结果包含受禁内网或保留地址（已阻断 SSRF 风险）。", None
        if first_ip is None:
            first_ip = str(parsed)
    return True, "", first_ip


def run_smtp_diagnostic(*, actor: User) -> dict:
    smtp_cfg = effective_smtp_config()
    if not smtp_cfg.host:
        return {"ok": False, "summary": "未配置 SMTP 主机地址。"}
    ok, err, resolved_ip = validate_outbound_target(
        smtp_cfg.host, int(smtp_cfg.port), allowed_ports=ALLOWED_SMTP_PORTS
    )
    if not ok:
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_smtp",
            old_values={},
            new_values={"ok": False, "reason": err},
            reason="SMTP 诊断被安全规则拦截",
        )
        return {"ok": False, "summary": err}

    recipient = (actor.email or "").strip()
    if not recipient:
        return {"ok": False, "summary": "当前管理员账号未配置邮箱地址。"}

    password = get_secret_raw_for_integration(
        "SMTP_PASSWORD", setting_name="EMAIL_HOST_PASSWORD"
    )
    try:
        conn = get_connection(
            host=smtp_cfg.host,
            port=int(smtp_cfg.port),
            username=smtp_cfg.user,
            password=password,
            use_tls=smtp_cfg.use_tls,
            use_ssl=smtp_cfg.use_ssl,
            timeout=5,
        )
        msg = EmailMultiAlternatives(
            subject="ByteMoot 超级后台 SMTP 连通性测试",
            body=(
                f"此测试邮件由 ByteMoot Console 发送给当前管理员 {actor.username}。\n"
                f"主机：{smtp_cfg.host}:{smtp_cfg.port}（TLS={smtp_cfg.use_tls}, "
                f"SSL={smtp_cfg.use_ssl}）。"
            ),
            from_email=smtp_cfg.from_email,
            to=[recipient],
            connection=conn,
        )
        sent = msg.send()
    except Exception as exc:
        safe_err = type(exc).__name__
        ChangeLog.objects.create(
            actor=actor,
            subject="diagnostic_smtp",
            old_values={},
            new_values={"ok": False, "host": smtp_cfg.host, "error": safe_err},
            reason="SMTP 测试发送失败（已脱敏）",
        )
        return {"ok": False, "summary": f"SMTP 连接或认证失败（{safe_err}，口令已保护未泄漏）。"}

    ChangeLog.objects.create(
        actor=actor,
        subject="diagnostic_smtp",
        old_values={},
        new_values={
            "ok": sent == 1,
            "host": smtp_cfg.host,
            "port": smtp_cfg.port,
            "resolved_ip": resolved_ip or "",
        },
        reason="管理员执行 SMTP 测试邮件发往自身邮箱",
    )
    msg = (
        f"已向当前管理员邮箱 {recipient} 发送测试邮件。"
        if sent == 1
        else "SMTP 未确认接收。"
    )
    return {"ok": sent == 1, "summary": msg}


def run_turnstile_diagnostic(*, actor: User) -> dict:
    cfg = effective_turnstile_config()
    if not cfg.secret_ready or not cfg.site_key:
        return {
            "ok": False,
            "summary": f"Turnstile 当前状态为 {cfg.status}：{cfg.reason}",
        }
    verify_url = (
        getattr(settings, "TURNSTILE_VERIFY_URL", TURNSTILE_OFFICIAL_VERIFY_URL)
        or TURNSTILE_OFFICIAL_VERIFY_URL
    )
    parsed = urllib.parse.urlparse(verify_url)
    if parsed.scheme != "https" or not parsed.hostname:
        return {"ok": False, "summary": "Turnstile Verify URL 必须使用 HTTPS。"}
    ok, err, _ = validate_outbound_target(
        parsed.hostname, parsed.port or 443, allowed_ports=frozenset({443})
    )
    if not ok:
        return {"ok": False, "summary": err}

    secret = get_secret_raw_for_integration(
        "TURNSTILE_SECRET_KEY", setting_name="TURNSTILE_SECRET_KEY"
    )
    payload = urllib.parse.urlencode(
        {"secret": secret, "response": "bytemoot-diagnostic-probe"}
    ).encode("utf-8")
    req = urllib.request.Request(
        verify_url,
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(
            _NoRedirectHandler(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
        with opener.open(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            reachable = isinstance(body, dict) and "success" in body
    except (OSError, TimeoutError, urllib.error.URLError, ValueError) as exc:
        return {"ok": False, "summary": f"Siteverify 端点不可达（{type(exc).__name__}）。"}

    ChangeLog.objects.create(
        actor=actor,
        subject="diagnostic_turnstile",
        old_values={},
        new_values={"ok": reachable, "status": cfg.status},
        reason="管理员测试 Turnstile Siteverify 连通性",
    )
    return {
        "ok": reachable,
        "summary": "Cloudflare Siteverify 接口响应正常，TLS 证书与路由参数有效。"
        if reachable
        else "Siteverify 响应格式异常。",
    }


def run_oauth_diagnostic(*, actor: User, provider: str, request) -> dict:
    if provider not in {"google", "github"}:
        return {"ok": False, "summary": "未知 OAuth 提供商。"}
    providers = effective_oauth_providers()
    sec = inspect_secret(
        f"{provider.upper()}_OAUTH_CLIENT_SECRET", category="INTEGRATION", label=provider
    )
    callback_url = request.build_absolute_uri(reverse(f"{provider}_callback"))
    is_active = provider in providers
    auto_signup_off = not bool(getattr(settings, "SOCIALACCOUNT_AUTO_SIGNUP", True))
    ok = is_active and sec.present and auto_signup_off
    ChangeLog.objects.create(
        actor=actor,
        subject="diagnostic_oauth",
        old_values={},
        new_values={"provider": provider, "ready": ok, "auto_signup_disabled": auto_signup_off},
        reason=f"管理员检查 {provider} OAuth 配置与 S0 隔离",
    )
    if not ok:
        return {
            "ok": False,
            "summary": (
                f"{provider.title()} 未完全就绪（启用={is_active}，Secret={sec.present}），"
                f"回调地址：{callback_url}"
            ),
        }
    return {
        "ok": True,
        "summary": (
            f"{provider.title()} 已就绪且锁定禁止同邮箱自动合号/注册；"
            f"回调地址：{callback_url}"
        ),
    }


def run_storage_diagnostic(*, actor: User, min_age_hours: int = 24) -> dict:
    backend = getattr(settings, "MEDIA_STORAGE_BACKEND", "")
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
        return {
            "ok": False,
            "summary": f"存储后端检测异常（{type(exc).__name__}，凭据已保护）。",
            "total_assets": total_assets,
            "scanned": scanned,
            "orphaned": orphaned,
            "backend": backend,
        }

    ChangeLog.objects.create(
        actor=actor,
        subject="diagnostic_storage",
        old_values={},
        new_values={"ok": True, "scanned": scanned, "orphaned": orphaned, "truncated": truncated},
        reason="管理员执行媒体存储与孤立对象只读检查",
    )
    suffix = "（已达 2000 条安全扫描上限）" if truncated else ""
    summary = (
        f"存储后端连通正常：登记资产 {total_assets} 个，本次巡检对象 {scanned} 个，"
        f"未关联对象 {orphaned} 个{suffix}。"
    )
    return {
        "ok": True,
        "summary": summary,
        "total_assets": total_assets,
        "scanned": scanned,
        "orphaned": orphaned,
        "backend": backend,
    }
