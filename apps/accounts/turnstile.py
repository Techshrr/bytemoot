"""Server-side Cloudflare Turnstile validation and risk-based trade gating."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

from apps.economy.services import get_or_create_wallet
from apps.web.client_address import client_address

TURNSTILE_FAIL_MESSAGE = "安全验证未通过或已过期，请刷新页面重新完成验证。"
DEFAULT_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def turnstile_site_key() -> str:
    return (getattr(settings, "TURNSTILE_SITE_KEY", "") or "").strip()


def turnstile_secret_key() -> str:
    return (getattr(settings, "TURNSTILE_SECRET_KEY", "") or "").strip()


def turnstile_enabled() -> bool:
    explicit = getattr(settings, "TURNSTILE_ENABLED", None)
    if explicit is False:
        return False
    return bool(turnstile_site_key() and turnstile_secret_key())


def _allowed_hostnames() -> set[str]:
    configured = {
        str(h).strip().lower()
        for h in getattr(settings, "TURNSTILE_HOSTNAMES", ()) or ()
        if str(h).strip()
    }
    if configured:
        return configured
    # Fallback to ALLOWED_HOSTS when TURNSTILE_HOSTNAMES is not set explicitly.
    return {
        str(h).strip().lower()
        for h in getattr(settings, "ALLOWED_HOSTS", ()) or ()
        if str(h).strip() and str(h).strip() != "*"
    }


def needs_trade_turnstile(user) -> bool:
    """Require Turnstile when enabled for Lv.0–Lv.1 non-superuser members posting trades."""
    if not turnstile_enabled():
        return False
    if user is None or not getattr(user, "is_authenticated", False):
        return True
    if getattr(user, "is_superuser", False):
        return False
    wallet = getattr(user, "economy_wallet", None)
    if wallet is None:
        wallet = get_or_create_wallet(user.pk, lock=False)
    return int(wallet.level or 0) <= 1


def verify_turnstile_token(request, *, expected_action: str) -> tuple[bool, str]:
    """Fail-closed canonical Turnstile siteverify before any DB transaction/lock."""
    if not turnstile_enabled():
        return True, ""

    token = (request.POST.get("cf-turnstile-response") or "").strip()
    if not token or len(token) > 2048:
        return False, TURNSTILE_FAIL_MESSAGE

    allowed_hosts = _allowed_hostnames()
    if not allowed_hosts:
        return False, TURNSTILE_FAIL_MESSAGE

    verify_url = getattr(settings, "TURNSTILE_VERIFY_URL", DEFAULT_VERIFY_URL) or DEFAULT_VERIFY_URL
    timeout = int(getattr(settings, "TURNSTILE_TIMEOUT_SECONDS", 8) or 8)
    payload = urllib.parse.urlencode(
        {
            "secret": turnstile_secret_key(),
            "response": token,
            "remoteip": client_address(request),
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        verify_url,
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status < 200 or resp.status >= 300:
                return False, TURNSTILE_FAIL_MESSAGE
            raw = resp.read().decode("utf-8")
            result = json.loads(raw)
    except (OSError, TimeoutError, urllib.error.URLError, ValueError):
        return False, TURNSTILE_FAIL_MESSAGE

    if not isinstance(result, dict) or result.get("success") is not True:
        return False, TURNSTILE_FAIL_MESSAGE

    action = (result.get("action") or "").strip()
    if expected_action and action != expected_action:
        return False, TURNSTILE_FAIL_MESSAGE

    hostname = (result.get("hostname") or "").strip().lower()
    if hostname not in allowed_hosts:
        return False, TURNSTILE_FAIL_MESSAGE

    return True, ""
