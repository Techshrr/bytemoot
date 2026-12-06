"""Tests for ADR-028 one-time email login code flow and S0 registration guard."""

from __future__ import annotations

import re

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse
from redis.exceptions import RedisError

from apps.accounts.login_code import (
    MAX_ATTEMPTS,
    LoginCodeError,
    request_login_code,
    verify_login_code,
)
from apps.accounts.models import LoginCode, SecurityEvent, User
from apps.accounts.services import RegistrationService
from apps.notifications.models import OutboxEvent
from apps.notifications.worker import process_next_registration
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "otp-test-correct-horse-921!"


def _create_active_user(username: str, email: str) -> User:
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(username=username, email=email, password=PASSWORD)
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    user.refresh_from_db()
    OutboxEvent.objects.filter(event_type="account.registered.v1").delete()
    return user


def test_login_code_never_auto_creates_accounts_and_works_under_closed_mode():
    user = _create_active_user("otpuser", "otpuser@example.test")
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})

    # Unknown email must not create any account or login code or outbox event.
    assert request_login_code("stranger@example.test") is False
    assert User.objects.filter(email="stranger@example.test").count() == 0
    assert LoginCode.objects.count() == 0

    # Active user receives 6-digit code via Outbox + mail-worker even when registration is CLOSED.
    assert request_login_code("OTPUSER@EXAMPLE.TEST") is True
    assert OutboxEvent.objects.filter(event_type="account.login_code_requested.v1").count() == 1

    mail.outbox.clear()
    assert process_next_registration("https://forum.example.test") is True
    assert len(mail.outbox) == 1
    match = re.search(r"\b(\d{6})\b", mail.outbox[0].body)
    assert match is not None
    code = match.group(1)

    # Wrong attempts increment counter and invalidate after MAX_ATTEMPTS.
    wrong = "000000" if code != "000000" else "999999"
    for _ in range(MAX_ATTEMPTS - 1):
        with pytest.raises(LoginCodeError):
            verify_login_code(user.email, wrong)
    logged_in = verify_login_code(user.email, code, address="203.0.113.10")
    assert logged_in.pk == user.pk
    assert SecurityEvent.objects.filter(user=user, kind=SecurityEvent.Kind.LOGIN_SUCCEEDED).exists()

    # Replay must fail.
    with pytest.raises(LoginCodeError):
        verify_login_code(user.email, code)


def test_login_code_five_failures_exhaust_code_and_web_views(monkeypatch):
    monkeypatch.setattr("apps.web.views._auth_budget", lambda *args, **kwargs: True)
    user = _create_active_user("otpweb", "otpweb@example.test")
    request_login_code(user.email)
    mail.outbox.clear()
    process_next_registration("https://forum.example.test")
    code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)
    wrong = "123456" if code != "123456" else "654321"

    for _ in range(MAX_ATTEMPTS):
        with pytest.raises(LoginCodeError):
            verify_login_code(user.email, wrong)

    # Even the previously valid code is now exhausted.
    with pytest.raises(LoginCodeError):
        verify_login_code(user.email, code)

    # Issue a fresh code and sign in through the web endpoint.
    c = Client()
    send_resp = c.post(
        reverse("login-code"),
        {"action": "send", "email": user.email},
    )
    assert send_resp.status_code == 200
    mail.outbox.clear()
    process_next_registration("https://forum.example.test")
    fresh_code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)

    verify_resp = c.post(
        reverse("login-code"),
        {"action": "verify", "email": user.email, "code": fresh_code},
    )
    assert verify_resp.status_code == 302
    assert c.session.get("_auth_user_id") == str(user.pk)


def test_login_code_fails_closed_when_redis_unavailable(monkeypatch):
    def boom(*args, **kwargs):
        raise RedisError("redis down")

    monkeypatch.setattr("apps.web.views._auth_budget", boom)
    c = Client()
    resp = c.post(
        reverse("login-code"),
        {"action": "send", "email": "anyone@example.test"},
    )
    assert resp.status_code == 503
