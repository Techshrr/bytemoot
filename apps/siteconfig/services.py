"""Audited site configuration, registration policy, and integration operations."""

import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.accounts.models import User
from common.net_safety import ALLOWED_SMTP_PORTS, allow_local_diagnostics, validate_outbound_target

from .models import ChangeLog, IntegrationConfig, RegistrationPolicy, SiteSettings
from .runtime import (
    effective_oauth_providers,
    invalidate_runtime_config_cache,
    is_smtp_host_authorized_for_deploy_secret,
)
from .secrets import inspect_secret


def _snapshot(policy):
    return {
        name: getattr(policy, name)
        for name in (
            'mode', 'email_signup_enabled', 'google_signup_enabled',
            'github_signup_enabled', 'version',
        )
    }


@transaction.atomic
def update_registration_policy(
    *, actor, mode, reason, email_signup_enabled=None, google_signup_enabled=None,
    github_signup_enabled=None, expected_version=None,
):
    actor = User.objects.select_for_update().filter(
        pk=getattr(actor, 'pk', None), is_active=True, is_superuser=True,
        status=User.Status.ACTIVE,
    ).first()
    if actor is None:
        raise PermissionDenied('An active administrator is required.')
    if mode not in RegistrationPolicy.Mode.values:
        raise ValidationError('Invalid registration mode.')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValidationError('A reason of 1–500 characters is required.')
    channels = {
        "email": email_signup_enabled, "google": google_signup_enabled,
        "github": github_signup_enabled,
    }
    for channel, enabled in channels.items():
        if enabled is not None and type(enabled) is not bool:
            raise ValidationError("Signup flags must be boolean.")
        if enabled and channel != "email" and channel not in effective_oauth_providers():
            raise ValidationError("Configure the provider before enabling its signup channel.")
    # Never recreate a missing policy as OPEN; deployment must seed it as CLOSED.
    policy = RegistrationPolicy.objects.select_for_update().get(pk=1)
    if expected_version is not None and policy.version != expected_version:
        raise PolicyConflict()
    before = _snapshot(policy)
    policy.mode = mode
    for channel, enabled in channels.items():
        if enabled is not None:
            setattr(policy, f"{channel}_signup_enabled", enabled)
    policy.version += 1
    policy.updated_by = actor
    policy.full_clean()
    policy.save()
    ChangeLog.objects.create(
        actor=actor, subject='registration_policy', old_values=before,
        new_values=_snapshot(policy), reason=reason.strip(), request_id=uuid.uuid4(),
    )
    transaction.on_commit(invalidate_runtime_config_cache)
    return policy


class PolicyConflict(Exception):
    pass


def _require_superuser(actor) -> User:
    found = User.objects.select_for_update().filter(
        pk=getattr(actor, "pk", None),
        is_active=True,
        is_superuser=True,
        status=User.Status.ACTIVE,
    ).first()
    if found is None:
        raise PermissionDenied("An active superuser is required.")
    return found


def _validate_reason(reason: str) -> str:
    cleaned = (reason or "").strip() if isinstance(reason, str) else ""
    if not cleaned or len(cleaned) > 500:
        raise ValidationError("请填写 1 至 500 字的变更说明。")
    return cleaned


def _site_snapshot(site: SiteSettings) -> dict:
    return {
        "site_name": site.site_name,
        "site_description": site.site_description,
        "site_keywords": site.site_keywords,
        "footer_notice": site.footer_notice,
        "legal_version": site.legal_version,
        "default_locale": site.default_locale,
        "maintenance_mode": site.maintenance_mode,
        "robots_indexing_enabled": site.robots_indexing_enabled,
        "version": site.version,
    }


@transaction.atomic
def update_site_settings(
    *,
    actor,
    reason: str,
    expected_version: int | None = None,
    site_name: str,
    site_description: str,
    site_keywords: str = "",
    footer_notice: str = "",
    legal_version: str = "v1.0-draft",
    default_locale: str = "zh-hans",
    maintenance_mode: bool = False,
    robots_indexing_enabled: bool = False,
) -> SiteSettings:
    actor = _require_superuser(actor)
    clean_reason = _validate_reason(reason)
    site, _ = SiteSettings.objects.select_for_update().get_or_create(pk=1)
    if expected_version is not None and site.version != expected_version:
        raise PolicyConflict()

    before = _site_snapshot(site)
    site.site_name = site_name.strip()
    site.site_description = site_description.strip()
    site.site_keywords = (site_keywords or "").strip()
    site.footer_notice = (footer_notice or "").strip()
    site.legal_version = (legal_version or "v1.0-draft").strip() or "v1.0-draft"
    site.default_locale = (default_locale or "zh-hans").strip() or "zh-hans"
    site.maintenance_mode = bool(maintenance_mode)
    site.robots_indexing_enabled = bool(robots_indexing_enabled)
    site.version += 1
    site.updated_by = actor
    site.full_clean()
    site.save()
    ChangeLog.objects.create(
        actor=actor,
        subject="site_settings",
        old_values=before,
        new_values=_site_snapshot(site),
        reason=clean_reason,
        request_id=uuid.uuid4(),
    )
    transaction.on_commit(invalidate_runtime_config_cache)
    return site


@transaction.atomic
def rollback_site_settings(
    *, actor, changelog_id: int, reason: str, expected_version: int | None = None
) -> SiteSettings:
    actor = _require_superuser(actor)
    clean_reason = _validate_reason(reason)
    entry = ChangeLog.objects.filter(pk=changelog_id, subject="site_settings").first()
    if entry is None or not isinstance(entry.old_values, dict) or not entry.old_values:
        raise ValidationError("未找到可回滚的历史站点配置快照。")
    snap = entry.old_values
    return update_site_settings(
        actor=actor,
        reason=f"[回滚至日志 #{entry.pk}] {clean_reason}"[:500],
        expected_version=expected_version,
        site_name=str(snap.get("site_name") or "ByteMoot"),
        site_description=str(snap.get("site_description") or "技术讨论社区"),
        site_keywords=str(snap.get("site_keywords") or ""),
        footer_notice=str(snap.get("footer_notice") or ""),
        legal_version=str(snap.get("legal_version") or "v1.0-draft"),
        default_locale=str(snap.get("default_locale") or "zh-hans"),
        maintenance_mode=bool(snap.get("maintenance_mode", False)),
        robots_indexing_enabled=bool(snap.get("robots_indexing_enabled", False)),
    )


def _integration_snapshot(cfg: IntegrationConfig) -> dict:
    return {
        "turnstile_enabled": cfg.turnstile_enabled,
        "turnstile_site_key": cfg.turnstile_site_key,
        "turnstile_hostnames": cfg.turnstile_hostnames,
        "turnstile_gate_auth": cfg.turnstile_gate_auth,
        "turnstile_gate_low_level_trade": cfg.turnstile_gate_low_level_trade,
        "google_oauth_enabled": cfg.google_oauth_enabled,
        "google_client_id": cfg.google_client_id,
        "github_oauth_enabled": cfg.github_oauth_enabled,
        "github_client_id": cfg.github_client_id,
        "smtp_enabled": cfg.smtp_enabled,
        "smtp_host": cfg.smtp_host,
        "smtp_port": cfg.smtp_port,
        "smtp_user": cfg.smtp_user,
        "smtp_use_tls": cfg.smtp_use_tls,
        "smtp_use_ssl": cfg.smtp_use_ssl,
        "smtp_from_email": cfg.smtp_from_email,
        "version": cfg.version,
    }


@transaction.atomic
def update_integration_config(
    *,
    actor,
    reason: str,
    expected_version: int | None = None,
    **updates,
) -> IntegrationConfig:
    actor = _require_superuser(actor)
    clean_reason = _validate_reason(reason)
    cfg, _ = IntegrationConfig.objects.select_for_update().get_or_create(pk=1)
    if expected_version is not None and cfg.version != expected_version:
        raise PolicyConflict()

    before = _integration_snapshot(cfg)
    allowed_fields = {
        "turnstile_enabled", "turnstile_site_key", "turnstile_hostnames",
        "turnstile_gate_auth", "turnstile_gate_low_level_trade",
        "google_oauth_enabled", "google_client_id",
        "github_oauth_enabled", "github_client_id",
        "smtp_enabled", "smtp_host", "smtp_port", "smtp_user",
        "smtp_use_tls", "smtp_use_ssl", "smtp_from_email",
    }
    for key, val in updates.items():
        if key not in allowed_fields:
            raise ValidationError(f"Unsupported integration setting: {key}")
        if isinstance(val, str):
            val = val.strip()
        setattr(cfg, key, val)

    if cfg.turnstile_enabled:
        ts_sec = inspect_secret(
            "TURNSTILE_SECRET_KEY",
            category="INTEGRATION",
            label="Turnstile Secret",
            setting_name="TURNSTILE_SECRET_KEY",
        )
        if not ts_sec.present:
            raise ValidationError("启用 Turnstile 前必须在部署环境配置 TURNSTILE_SECRET_KEY。")
        if not cfg.turnstile_site_key:
            raise ValidationError("启用 Turnstile 前必须填写 Site Key。")
        hosts = [h.strip().lower() for h in (cfg.turnstile_hostnames or "").split(",") if h.strip()]
        if not settings.DEBUG and any(h in ("localhost", "127.0.0.1") for h in hosts):
            raise ValidationError("非调试模式禁止在 Turnstile 白名单域名中包含本机地址。")

    for prov, flag, cid_attr, env_name in (
        ("google", "google_oauth_enabled", "google_client_id", "GOOGLE_OAUTH_CLIENT_SECRET"),
        ("github", "github_oauth_enabled", "github_client_id", "GITHUB_OAUTH_CLIENT_SECRET"),
    ):
        if getattr(cfg, flag):
            sec = inspect_secret(env_name, category="INTEGRATION", label=env_name)
            cid = getattr(cfg, cid_attr) or (
                ((getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}).get(prov) or {})
                .get("APP", {})
                .get("client_id", "")
            )
            if not sec.present or not cid:
                raise ValidationError(
                    f"启用 {prov.title()} 登录前必须配置 Client ID 与部署 Secret。"
                )

    if cfg.smtp_enabled:
        if cfg.smtp_use_tls and cfg.smtp_use_ssl:
            raise ValidationError("SMTP TLS 与 SSL 不可同时启用。")
        if not cfg.smtp_host:
            raise ValidationError("启用自定义 SMTP 前必须填写主机地址。")
        if int(cfg.smtp_port) not in ALLOWED_SMTP_PORTS:
            raise ValidationError(
                f"SMTP 端口仅允许 {sorted(ALLOWED_SMTP_PORTS)}。"
            )
        clean_host = cfg.smtp_host.strip().lower()
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in clean_host):
            raise ValidationError("SMTP 主机名包含非法控制字符。")
        if clean_host in {"localhost", "localhost.localdomain", "::1", "127.0.0.1"}:
            if not allow_local_diagnostics():
                raise ValidationError("非测试环境禁止将自定义 SMTP 主机设为本机环回地址。")
        try:
            import ipaddress

            ip_lit = ipaddress.ip_address(clean_host.strip("[]"))
        except ValueError:
            ip_lit = None
        if ip_lit is not None and not allow_local_diagnostics():
            ok_ip, err_ip, _ = validate_outbound_target(
                clean_host, int(cfg.smtp_port), allowed_ports=ALLOWED_SMTP_PORTS
            )
            if not ok_ip:
                raise ValidationError(err_ip)
        smtp_sec = inspect_secret(
            "SMTP_PASSWORD",
            category="INTEGRATION",
            label="SMTP_PASSWORD",
            setting_name="EMAIL_HOST_PASSWORD",
        )
        if smtp_sec.present:
            deploy_host = (getattr(settings, "EMAIL_HOST", "") or "").strip()
            allowed_hosts = tuple(getattr(settings, "SMTP_ALLOWED_HOSTS", ()) or ())
            if not is_smtp_host_authorized_for_deploy_secret(
                clean_host, deploy_host=deploy_host, allowed_hosts=allowed_hosts
            ):
                raise ValidationError(
                    "安全策略禁止将部署层 SMTP_PASSWORD 发送至未授权主机；"
                    "请先在部署环境变量 SMTP_ALLOWED_HOSTS 中登记该主机。"
                )

    cfg.version += 1
    cfg.updated_by = actor
    cfg.full_clean()
    cfg.save()
    ChangeLog.objects.create(
        actor=actor,
        subject="integration_config",
        old_values=before,
        new_values=_integration_snapshot(cfg),
        reason=clean_reason,
        request_id=uuid.uuid4(),
    )
    transaction.on_commit(invalidate_runtime_config_cache)
    return cfg
