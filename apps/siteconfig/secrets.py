"""Read-only SecretProvider status inspector (ADR-012 / ADR-034).

Never exposes, returns, logs, or serializes plaintext secret values.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings


@dataclass(frozen=True)
class SecretStatus:
    key_name: str
    category: str
    label: str
    present: bool
    source: str
    source_label: str
    updated_at: datetime | None


CORE_SECRET_SPECS = (
    ("DJANGO_SECRET_KEY", "SECRET_KEY", "网站核心安全密钥"),
    ("DB_PASSWORD", "DB_PASSWORD", "数据库访问密码"),
    ("REDIS_PASSWORD", "REDIS_PASSWORD", "缓存服务密码"),
    ("INVITATION_CODE_KEY", "INVITATION_CODE_KEYS", "邀请码加密密钥"),
    ("INVITATION_EMAIL_KEY", "INVITATION_EMAIL_KEYS", "邀请邮箱校验密钥"),
)

INTEGRATION_SECRET_SPECS = (
    ("TURNSTILE_SECRET_KEY", "TURNSTILE_SECRET_KEY", "Cloudflare 人机验证密钥"),
    ("GOOGLE_OAUTH_CLIENT_SECRET", "", "Google 登录密钥"),
    ("GITHUB_OAUTH_CLIENT_SECRET", "", "GitHub 登录密钥"),
    ("SMTP_PASSWORD", "EMAIL_HOST_PASSWORD", "邮件服务密码"),
    ("R2_ACCESS_KEY_ID", "R2_ACCESS_KEY_ID", "对象存储访问 ID"),
    ("R2_SECRET_ACCESS_KEY", "R2_SECRET_ACCESS_KEY", "对象存储访问密钥"),
)


def _setting_present(setting_name: str, env_name: str) -> bool:
    if setting_name:
        val = getattr(settings, setting_name, None)
        if isinstance(val, dict):
            return bool(val)
        if bool(str(val).strip() if val is not None else False):
            return True
    if env_name == "DB_PASSWORD":
        return bool(settings.DATABASES.get("default", {}).get("PASSWORD"))
    if env_name == "GOOGLE_OAUTH_CLIENT_SECRET":
        app = (getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}).get("google", {})
        return bool((app.get("APP") or {}).get("secret"))
    if env_name == "GITHUB_OAUTH_CLIENT_SECRET":
        app = (getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}).get("github", {})
        return bool((app.get("APP") or {}).get("secret"))
    return False


def inspect_secret(
    env_name: str, *, category: str, label: str, setting_name: str = ""
) -> SecretStatus:
    raw_file = (os.environ.get(f"{env_name}_FILE") or "").strip()
    if raw_file:
        path = Path(raw_file)
        try:
            stat = path.stat()
            content = path.read_text(encoding="utf-8").strip()
            mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
            return SecretStatus(
                key_name=env_name,
                category=category,
                label=label,
                present=bool(content),
                source="FILE" if content else "UNSET",
                source_label="由服务器安全文件提供" if content else "服务器密钥文件为空",
                updated_at=mtime if content else None,
            )
        except OSError:
            return SecretStatus(
                key_name=env_name,
                category=category,
                label=label,
                present=False,
                source="UNSET",
                source_label="服务器密钥文件不可读",
                updated_at=None,
            )

    raw_env = (os.environ.get(env_name) or "").strip()
    if raw_env:
        return SecretStatus(
            key_name=env_name,
            category=category,
            label=label,
            present=True,
            source="ENV",
            source_label="由服务器安全配置提供",
            updated_at=None,
        )

    if _setting_present(setting_name, env_name):
        return SecretStatus(
            key_name=env_name,
            category=category,
            label=label,
            present=True,
            source="SETTINGS",
            source_label="由服务器配置提供",
            updated_at=None,
        )

    return SecretStatus(
        key_name=env_name,
        category=category,
        label=label,
        present=False,
        source="UNSET",
        source_label="尚未配置",
        updated_at=None,
    )


def get_secret_raw_for_integration(env_name: str, *, setting_name: str = "") -> str:
    """Internal server-only reader for active external adapters; never expose to UI/logs."""
    raw_file = (os.environ.get(f"{env_name}_FILE") or "").strip()
    if raw_file:
        try:
            val = Path(raw_file).read_text(encoding="utf-8").strip()
            if val:
                return val
        except OSError:
            pass
    raw_env = (os.environ.get(env_name) or "").strip()
    if raw_env:
        return raw_env
    if setting_name:
        val = getattr(settings, setting_name, "")
        if isinstance(val, str) and val.strip():
            return val.strip()
    if env_name == "GOOGLE_OAUTH_CLIENT_SECRET":
        app = (getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}).get("google", {})
        return str((app.get("APP") or {}).get("secret") or "")
    if env_name == "GITHUB_OAUTH_CLIENT_SECRET":
        app = (getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}).get("github", {})
        return str((app.get("APP") or {}).get("secret") or "")
    return ""


def inspect_all_secrets() -> dict[str, list[SecretStatus]]:
    core = [
        inspect_secret(env, category="CORE", label=label, setting_name=setting)
        for env, setting, label in CORE_SECRET_SPECS
    ]
    integrations = [
        inspect_secret(env, category="INTEGRATION", label=label, setting_name=setting)
        for env, setting, label in INTEGRATION_SECRET_SPECS
    ]
    return {"core": core, "integrations": integrations}
