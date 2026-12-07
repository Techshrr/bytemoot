"""Layered runtime configuration resolver & multi-worker cache invalidation (ADR-034).

Precedence: Deployment Enforced Config & SecretProvider > PostgreSQL DB Config > Code Defaults.
PostgreSQL is the durable source of truth; Redis is cache-only and never weakens security gates.
Uses epoch-versioned cache keys and CAS double-check before caching to eliminate stale write races.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError

from apps.siteconfig.models import IntegrationConfig, RegistrationPolicy, SiteSettings
from apps.siteconfig.secrets import get_secret_raw_for_integration, inspect_secret
from common.net_safety import ALLOWED_SMTP_PORTS

logger = logging.getLogger(__name__)
RUNTIME_LEGACY_CACHE_KEY = "bytemoot:runtime_config:v1"
RUNTIME_EPOCH_KEY = "bytemoot:runtime_config:epoch:v2"
RUNTIME_SNAP_PREFIX = "bytemoot:runtime_config:snap:v2:"
RUNTIME_CACHE_TTL = 30

STATE_READY = "READY"
STATE_DISABLED = "DISABLED"
STATE_UNCONFIGURED = "UNCONFIGURED"
STATE_MISCONFIGURED = "MISCONFIGURED"
STATE_UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class TurnstileRuntimeConfig:
    status: str
    enabled: bool
    site_key: str
    secret_ready: bool
    hostnames: tuple[str, ...]
    gate_auth: bool
    gate_low_level_trade: bool
    source: str
    reason: str = ""


@dataclass(frozen=True)
class SmtpRuntimeConfig:
    status: str
    enabled: bool
    host: str
    port: int
    user: str
    use_tls: bool
    use_ssl: bool
    from_email: str
    password_ready: bool
    source: str
    db_override: bool
    reason: str = ""
    credential_authorized: bool = True
    allowed_hosts: tuple[str, ...] = ()


def _safe_epoch_read() -> int | None:
    try:
        val = cache.get(RUNTIME_EPOCH_KEY)
        if isinstance(val, int):
            return val
        init_epoch = time.time_ns()
        cache.add(RUNTIME_EPOCH_KEY, init_epoch, None)
        val2 = cache.get(RUNTIME_EPOCH_KEY)
        return val2 if isinstance(val2, int) else None
    except Exception:
        logger.debug("Redis unavailable while reading runtime config epoch", exc_info=True)
        return None


def invalidate_runtime_config_cache() -> None:
    """Atomically advance the config epoch so stale in-flight reads cannot overwrite cache."""
    try:
        cache.delete(RUNTIME_LEGACY_CACHE_KEY)
        try:
            cache.incr(RUNTIME_EPOCH_KEY)
        except ValueError:
            cache.add(RUNTIME_EPOCH_KEY, time.time_ns(), None)
            try:
                cache.incr(RUNTIME_EPOCH_KEY)
            except Exception:
                cache.set(RUNTIME_EPOCH_KEY, time.time_ns(), None)
    except Exception:
        logger.warning(
            "Failed to advance runtime config cache epoch in Redis; workers will rely on TTL/DB",
            exc_info=True,
        )


def _fetch_db_snapshot() -> dict | None:
    epoch_before = _safe_epoch_read()
    if epoch_before is not None:
        try:
            cached = cache.get(f"{RUNTIME_SNAP_PREFIX}{epoch_before}")
            if (
                isinstance(cached, dict)
                and cached.get("_epoch") == epoch_before
                and "site" in cached
                and "integration" in cached
            ):
                return cached
        except Exception:
            pass

    try:
        site = SiteSettings.objects.filter(pk=1).first()
        integ = IntegrationConfig.objects.filter(pk=1).first()
        policy = RegistrationPolicy.objects.filter(pk=1).first()
    except DatabaseError:
        return None

    snap = {
        "_epoch": epoch_before,
        "site": {
            "site_name": site.site_name if site else "ByteMoot",
            "site_description": (
                site.site_description if site else "极客技术、基础设施测评与可信资源交易社区"
            ),
            "site_keywords": site.site_keywords if site else "",
            "footer_notice": site.footer_notice if site else "",
            "legal_version": site.legal_version if site else "v1.0-draft",
            "default_locale": site.default_locale if site else "zh-hans",
            "maintenance_mode": bool(site.maintenance_mode) if site else False,
            "robots_indexing_enabled": bool(site.robots_indexing_enabled) if site else False,
            "version": int(site.version) if site else 1,
        },
        "policy_mode": policy.mode if policy else RegistrationPolicy.Mode.CLOSED,
        "integration": {
            "turnstile_enabled": bool(integ.turnstile_enabled) if integ else False,
            "turnstile_site_key": integ.turnstile_site_key if integ else "",
            "turnstile_hostnames": integ.turnstile_hostnames if integ else "",
            "turnstile_gate_auth": bool(integ.turnstile_gate_auth) if integ else True,
            "turnstile_gate_low_level_trade": (
                bool(integ.turnstile_gate_low_level_trade) if integ else True
            ),
            "google_oauth_enabled": bool(integ.google_oauth_enabled) if integ else False,
            "google_client_id": integ.google_client_id if integ else "",
            "github_oauth_enabled": bool(integ.github_oauth_enabled) if integ else False,
            "github_client_id": integ.github_client_id if integ else "",
            "smtp_enabled": bool(integ.smtp_enabled) if integ else False,
            "smtp_host": integ.smtp_host if integ else "",
            "smtp_port": int(integ.smtp_port) if integ else 587,
            "smtp_user": integ.smtp_user if integ else "",
            "smtp_use_tls": bool(integ.smtp_use_tls) if integ else True,
            "smtp_use_ssl": bool(integ.smtp_use_ssl) if integ else False,
            "smtp_from_email": integ.smtp_from_email if integ else "",
            "version": int(integ.version) if integ else 1,
        },
    }
    if epoch_before is not None:
        try:
            # Double-check epoch after DB read so a concurrent commit invalidates this write.
            epoch_after = cache.get(RUNTIME_EPOCH_KEY)
            if epoch_after == epoch_before:
                cache.add(f"{RUNTIME_SNAP_PREFIX}{epoch_before}", snap, RUNTIME_CACHE_TTL)
        except Exception:
            pass
    return snap


def _split_hosts(raw: str) -> tuple[str, ...]:
    return tuple(h.strip().lower() for h in (raw or "").split(",") if h.strip())


def is_smtp_host_authorized_for_deploy_secret(
    target_host: str,
    *,
    deploy_host: str,
    allowed_hosts: tuple[str, ...],
) -> bool:
    """Bind deployment SMTP_PASSWORD strictly to allowlisted or deploy-configured SMTP hosts."""
    clean_target = (target_host or "").strip().lower().rstrip(".")
    if not clean_target:
        return False
    normalized_allow = tuple(
        str(h).strip().lower().rstrip(".") for h in allowed_hosts if str(h).strip()
    )
    if normalized_allow:
        return clean_target in normalized_allow
    clean_deploy = (deploy_host or "").strip().lower().rstrip(".")
    if clean_deploy and clean_deploy not in {"localhost", "127.0.0.1", "::1"}:
        return clean_target == clean_deploy
    return False


def effective_turnstile_config() -> TurnstileRuntimeConfig:
    explicit = getattr(settings, "TURNSTILE_ENABLED", None)
    deploy_site = (getattr(settings, "TURNSTILE_SITE_KEY", "") or "").strip()
    secret_st = inspect_secret(
        "TURNSTILE_SECRET_KEY",
        category="INTEGRATION",
        label="Cloudflare Turnstile Secret Key",
        setting_name="TURNSTILE_SECRET_KEY",
    )
    deploy_hosts = tuple(
        str(h).strip().lower()
        for h in getattr(settings, "TURNSTILE_HOSTNAMES", ()) or ()
        if str(h).strip()
    )

    if explicit is False:
        return TurnstileRuntimeConfig(
            status=STATE_DISABLED,
            enabled=False,
            site_key="",
            secret_ready=secret_st.present,
            hostnames=deploy_hosts,
            gate_auth=True,
            gate_low_level_trade=True,
            source="DEPLOY_OVERRIDE",
            reason="部署层显式关闭 Turnstile",
        )

    snap = _fetch_db_snapshot()
    if snap is None:
        if deploy_site and secret_st.present:
            return TurnstileRuntimeConfig(
                status=STATE_UNAVAILABLE,
                enabled=True,
                site_key=deploy_site,
                secret_ready=True,
                hostnames=deploy_hosts,
                gate_auth=True,
                gate_low_level_trade=True,
                source="FAIL_CLOSED_DEPLOY",
                reason="配置库暂不可用，保持部署层已启用的 Turnstile 防护",
            )
        return TurnstileRuntimeConfig(
            status=STATE_UNAVAILABLE,
            enabled=False,
            site_key="",
            secret_ready=secret_st.present,
            hostnames=deploy_hosts,
            gate_auth=True,
            gate_low_level_trade=True,
            source="UNAVAILABLE",
            reason="配置库不可用",
        )

    integ = snap["integration"]
    if explicit is True and deploy_site and secret_st.present:
        site_key = deploy_site
        hosts = deploy_hosts or _split_hosts(integ["turnstile_hostnames"])
        return TurnstileRuntimeConfig(
            status=STATE_READY,
            enabled=True,
            site_key=site_key,
            secret_ready=True,
            hostnames=hosts,
            gate_auth=True,
            gate_low_level_trade=True,
            source="DEPLOY",
            reason="部署层配置已启用",
        )

    site_key = (integ["turnstile_site_key"] or deploy_site).strip()
    hosts = _split_hosts(integ["turnstile_hostnames"]) or deploy_hosts
    wants_enabled = bool(integ["turnstile_enabled"]) or bool(deploy_site and secret_st.present)

    if not wants_enabled:
        return TurnstileRuntimeConfig(
            status=STATE_DISABLED,
            enabled=False,
            site_key=site_key,
            secret_ready=secret_st.present,
            hostnames=hosts,
            gate_auth=bool(integ["turnstile_gate_auth"]),
            gate_low_level_trade=bool(integ["turnstile_gate_low_level_trade"]),
            source="DB" if integ["turnstile_site_key"] else "DEFAULT",
            reason="管理员已停用或未启用",
        )

    if not secret_st.present:
        return TurnstileRuntimeConfig(
            status=STATE_UNCONFIGURED,
            enabled=False,
            site_key=site_key,
            secret_ready=False,
            hostnames=hosts,
            gate_auth=bool(integ["turnstile_gate_auth"]),
            gate_low_level_trade=bool(integ["turnstile_gate_low_level_trade"]),
            source="SECRET_MISSING",
            reason="缺少部署级 TURNSTILE_SECRET_KEY",
        )
    if not site_key:
        return TurnstileRuntimeConfig(
            status=STATE_MISCONFIGURED,
            enabled=False,
            site_key="",
            secret_ready=True,
            hostnames=hosts,
            gate_auth=bool(integ["turnstile_gate_auth"]),
            gate_low_level_trade=bool(integ["turnstile_gate_low_level_trade"]),
            source="DB",
            reason="已开启 Turnstile 但缺少 Site Key",
        )

    if not settings.DEBUG and any(h in ("localhost", "127.0.0.1") for h in hosts):
        return TurnstileRuntimeConfig(
            status=STATE_MISCONFIGURED,
            enabled=False,
            site_key=site_key,
            secret_ready=True,
            hostnames=hosts,
            gate_auth=bool(integ["turnstile_gate_auth"]),
            gate_low_level_trade=bool(integ["turnstile_gate_low_level_trade"]),
            source="DB",
            reason="生产模式禁止在 Turnstile 允许域名中包含 localhost / 127.0.0.1",
        )

    return TurnstileRuntimeConfig(
        status=STATE_READY,
        enabled=True,
        site_key=site_key,
        secret_ready=True,
        hostnames=hosts,
        gate_auth=bool(integ["turnstile_gate_auth"]),
        gate_low_level_trade=bool(integ["turnstile_gate_low_level_trade"]),
        source="DB" if integ["turnstile_site_key"] else "DEPLOY",
        reason="配置已就绪",
    )


def effective_oauth_providers() -> dict[str, dict]:
    """Return active OAuth providers (Deploy > DB > Default; secrets remain deploy-only)."""
    deploy_providers = getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}
    snap = _fetch_db_snapshot()
    integ = snap["integration"] if snap else {}

    result: dict[str, dict] = {}
    specs = (
        ("google", ["openid", "email", "profile"], "GOOGLE_OAUTH_CLIENT_SECRET"),
        ("github", ["user:email"], "GITHUB_OAUTH_CLIENT_SECRET"),
    )
    for provider, scope, secret_env in specs:
        deploy_cfg = deploy_providers.get(provider)
        deploy_app = (deploy_cfg or {}).get("APP") or {}
        deploy_cid = str(deploy_app.get("client_id") or "").strip()
        secret_val = get_secret_raw_for_integration(secret_env)

        db_cid = str(integ.get(f"{provider}_client_id") or "").strip()
        db_flag = bool(integ.get(f"{provider}_oauth_enabled"))
        client_id = deploy_cid or db_cid
        if not secret_val or not client_id:
            continue
        if snap is None:
            if deploy_cfg and deploy_cid:
                result[provider] = deploy_cfg
            continue
        enabled = bool(deploy_cid) or db_flag
        if enabled:
            result[provider] = {
                "SCOPE": scope,
                "OAUTH_PKCE_ENABLED": provider == "google",
                "APP": {"client_id": client_id, "secret": secret_val},
            }
    return result


def inflight_oauth_provider_config(provider: str) -> dict | None:
    """Resolve provider credentials for an already-started callback even if newly disabled."""
    active = effective_oauth_providers()
    if provider in active:
        return active[provider]
    specs = {
        "google": (["openid", "email", "profile"], "GOOGLE_OAUTH_CLIENT_SECRET"),
        "github": (["user:email"], "GITHUB_OAUTH_CLIENT_SECRET"),
    }
    if provider not in specs:
        return None
    scope, secret_env = specs[provider]
    secret_val = get_secret_raw_for_integration(secret_env)
    if not secret_val:
        return None
    deploy_providers = getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}
    deploy_cid = str(
        ((deploy_providers.get(provider) or {}).get("APP") or {}).get("client_id") or ""
    ).strip()
    snap = _fetch_db_snapshot()
    integ = snap["integration"] if snap else {}
    db_cid = str(integ.get(f"{provider}_client_id") or "").strip()
    client_id = deploy_cid or db_cid
    if not client_id:
        return None
    return {
        "SCOPE": scope,
        "OAUTH_PKCE_ENABLED": provider == "google",
        "APP": {"client_id": client_id, "secret": secret_val},
    }


def oauth_provider_status(provider: str) -> dict:
    deploy_providers = getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}
    snap = _fetch_db_snapshot()
    integ = snap["integration"] if snap else {}
    secret_env = f"{provider.upper()}_OAUTH_CLIENT_SECRET"
    secret_st = inspect_secret(secret_env, category="INTEGRATION", label=secret_env)
    deploy_cid = str(
        ((deploy_providers.get(provider) or {}).get("APP") or {}).get("client_id") or ""
    )
    db_cid = str(integ.get(f"{provider}_client_id") or "").strip()
    active_providers = effective_oauth_providers()
    if provider in active_providers:
        status = STATE_READY
    elif snap is None:
        status = STATE_UNAVAILABLE
    elif not secret_st.present and (bool(integ.get(f"{provider}_oauth_enabled")) or db_cid):
        status = STATE_UNCONFIGURED
    elif bool(integ.get(f"{provider}_oauth_enabled")) and not (db_cid or deploy_cid):
        status = STATE_MISCONFIGURED
    else:
        status = STATE_DISABLED
    return {
        "provider": provider,
        "status": status,
        "enabled": provider in active_providers,
        "client_id": db_cid or deploy_cid,
        "secret_status": secret_st,
        "source": "DB" if db_cid else ("DEPLOY" if deploy_cid else "UNSET"),
    }


def effective_smtp_config() -> SmtpRuntimeConfig:
    deploy_host = (getattr(settings, "EMAIL_HOST", "") or "").strip()
    deploy_port = int(getattr(settings, "EMAIL_PORT", 587) or 587)
    deploy_user = (getattr(settings, "EMAIL_HOST_USER", "") or "").strip()
    deploy_tls = bool(getattr(settings, "EMAIL_USE_TLS", True))
    deploy_ssl = bool(getattr(settings, "EMAIL_USE_SSL", False))
    deploy_from = (
        getattr(settings, "DEFAULT_FROM_EMAIL", "") or "ByteMoot <noreply@bytemoot.local>"
    ).strip()
    allowed_hosts = tuple(
        str(h).strip().lower()
        for h in (getattr(settings, "SMTP_ALLOWED_HOSTS", ()) or ())
        if str(h).strip()
    )
    secret_st = inspect_secret(
        "SMTP_PASSWORD",
        category="INTEGRATION",
        label="SMTP 发信认证口令",
        setting_name="EMAIL_HOST_PASSWORD",
    )
    snap = _fetch_db_snapshot()
    if snap is None:
        return SmtpRuntimeConfig(
            status=STATE_UNAVAILABLE,
            enabled=False,
            host=deploy_host,
            port=deploy_port,
            user=deploy_user,
            use_tls=deploy_tls,
            use_ssl=deploy_ssl,
            from_email=deploy_from,
            password_ready=secret_st.present,
            source="DEPLOY",
            db_override=False,
            reason="配置库不可用，回退部署默认 SMTP",
            credential_authorized=True,
            allowed_hosts=allowed_hosts,
        )

    integ = snap["integration"]
    db_override = bool(integ["smtp_enabled"] and integ["smtp_host"].strip())
    host = integ["smtp_host"].strip() if db_override else deploy_host
    port = int(integ["smtp_port"]) if db_override else deploy_port
    user = integ["smtp_user"].strip() if db_override else deploy_user
    use_tls = bool(integ["smtp_use_tls"]) if db_override else deploy_tls
    use_ssl = bool(integ["smtp_use_ssl"]) if db_override else deploy_ssl
    from_email = integ["smtp_from_email"].strip() or deploy_from

    if db_override:
        cred_auth = is_smtp_host_authorized_for_deploy_secret(
            host, deploy_host=deploy_host, allowed_hosts=allowed_hosts
        )
        if use_tls and use_ssl:
            status = STATE_MISCONFIGURED
            reason = "TLS 与 SSL 不可同时启用"
        elif not host:
            status = STATE_MISCONFIGURED
            reason = "缺少 SMTP Host"
        elif port not in ALLOWED_SMTP_PORTS:
            status = STATE_MISCONFIGURED
            reason = f"SMTP 端口 {port} 不在允许白名单 {sorted(ALLOWED_SMTP_PORTS)} 内"
        elif secret_st.present and not cred_auth:
            status = STATE_MISCONFIGURED
            reason = (
                "目标 SMTP 主机未在部署层 SMTP_ALLOWED_HOSTS 授权列表中，"
                "安全策略已阻断发送部署级 SMTP_PASSWORD"
            )
        elif not secret_st.present and user:
            status = STATE_UNCONFIGURED
            reason = "已填写 SMTP 用户名但缺少部署级 SMTP_PASSWORD"
        else:
            status = STATE_READY
            reason = "已使用后台非敏感配置 + SecretProvider 授权口令"
        return SmtpRuntimeConfig(
            status=status,
            enabled=status == STATE_READY,
            host=host,
            port=port,
            user=user,
            use_tls=use_tls,
            use_ssl=use_ssl,
            from_email=from_email,
            password_ready=secret_st.present,
            source="DB",
            db_override=True,
            reason=reason,
            credential_authorized=cred_auth if secret_st.present else True,
            allowed_hosts=allowed_hosts,
        )

    is_deploy_ready = bool(host and host != "localhost")
    return SmtpRuntimeConfig(
        status=STATE_READY if is_deploy_ready else STATE_DISABLED,
        enabled=is_deploy_ready,
        host=host,
        port=port,
        user=user,
        use_tls=use_tls,
        use_ssl=use_ssl,
        from_email=from_email,
        password_ready=secret_st.present,
        source="DEPLOY",
        db_override=False,
        reason="使用部署默认 SMTP 配置" if is_deploy_ready else "尚未在后台启用自定义 SMTP",
        credential_authorized=True,
        allowed_hosts=allowed_hosts,
    )
