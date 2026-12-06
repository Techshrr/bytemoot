"""Tests for ADR-032 Cloudflare Turnstile verification, CSP scoping, and S0 lock safety."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.economy.models import Wallet
from apps.invitations.models import Invitation
from apps.invitations.services import issue
from apps.nodes.models import Group, Node
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "turnstile-test-password-921!"


class _FakeHTTPResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_turnstile_disabled_keeps_strict_csp():
    c = Client()
    resp = c.get(reverse("login"))
    assert resp.status_code == 200
    assert resp["Content-Security-Policy"] == (
        "default-src 'self'; object-src 'none'; base-uri 'self'; "
        "frame-ancestors 'none'; form-action 'self'"
    )
    assert "challenges.cloudflare.com" not in resp.content.decode("utf-8")


@override_settings(
    TURNSTILE_SITE_KEY="1x00000000000000000000AA",
    TURNSTILE_SECRET_KEY="1x0000000000000000000000000000000AA",
    TURNSTILE_HOSTNAMES=("testserver",),
    TURNSTILE_ENABLED=True,
    INVITATION_CODE_KEYS={1: "turnstile-test-invitation-code-key!"},
    INVITATION_EMAIL_KEYS={1: "turnstile-test-invitation-email-key!"},
)
def test_turnstile_enabled_scopes_csp_and_gates_auth_before_invite_consumption():
    admin = User.objects.create_superuser("ts_admin", "ts_admin@example.test", PASSWORD)
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "INVITE_ONLY", "email_signup_enabled": True}
    )
    raw_invite = issue(actor=admin, max_uses=1, note="Turnstile test invite")
    inv_row = Invitation.objects.get(note="Turnstile test invite")

    c = Client()
    # Protected auth routes relax ONLY Turnstile origins without 'unsafe-inline'.
    login_resp = c.get(reverse("login"))
    csp = login_resp["Content-Security-Policy"]
    assert "script-src 'self' https://challenges.cloudflare.com" in csp
    assert "frame-src https://challenges.cloudflare.com" in csp
    assert "unsafe-inline" not in csp
    assert 'data-sitekey="1x00000000000000000000AA"' in login_resp.content.decode("utf-8")

    # Non-Turnstile routes keep strict default-src 'self'.
    home_resp = c.get(reverse("home"))
    assert "challenges.cloudflare.com" not in home_resp["Content-Security-Policy"]

    # Missing token on signup fails closed BEFORE RegistrationService consumes the invite.
    bad_signup = c.post(
        reverse("signup"),
        {
            "username": "ts_blocked",
            "email": "ts_blocked@example.test",
            "password": PASSWORD,
            "invite_code": raw_invite,
        },
    )
    assert bad_signup.status_code == 400
    assert not User.objects.filter(username="ts_blocked").exists()
    inv_row.refresh_from_db()
    assert inv_row.uses == 0

    # Wrong action or wrong hostname fails closed.
    with patch(
        "apps.accounts.turnstile.urllib.request.urlopen",
        return_value=_FakeHTTPResponse(
            {"success": True, "action": "wrong_action", "hostname": "testserver"}
        ),
    ):
        wrong_act = c.post(
            reverse("login"),
            {"email": "x@example.test", "password": PASSWORD, "cf-turnstile-response": "tok"},
        )
        assert wrong_act.status_code == 400

    with patch(
        "apps.accounts.turnstile.urllib.request.urlopen",
        return_value=_FakeHTTPResponse(
            {"success": True, "action": "signup", "hostname": "evil.example"}
        ),
    ):
        wrong_host = c.post(
            reverse("signup"),
            {
                "username": "ts_blocked2",
                "email": "ts_blocked2@example.test",
                "password": PASSWORD,
                "invite_code": raw_invite,
                "cf-turnstile-response": "tok",
            },
        )
        assert wrong_host.status_code == 400
        assert not User.objects.filter(username="ts_blocked2").exists()

    # Network failure fails closed cleanly (400, no 500).
    with patch(
        "apps.accounts.turnstile.urllib.request.urlopen",
        side_effect=TimeoutError("siteverify timeout"),
    ):
        net_fail = c.post(
            reverse("recover-account"),
            {"email": "a@example.test", "cf-turnstile-response": "tok"},
        )
        assert net_fail.status_code == 400

    # Valid siteverify lets signup proceed cleanly and atomically consume the invite.
    with (
        patch("apps.web.views._signup_budget", return_value=True),
        patch(
            "apps.accounts.turnstile.urllib.request.urlopen",
            return_value=_FakeHTTPResponse(
                {"success": True, "action": "signup", "hostname": "testserver"}
            ),
        ),
    ):
        ok_resp = c.post(
            reverse("signup"),
            {
                "username": "ts_allowed",
                "email": "ts_allowed@example.test",
                "password": PASSWORD,
                "invite_code": raw_invite,
                "cf-turnstile-response": "valid-tok",
            },
        )
        assert ok_resp.status_code == 200
        assert User.objects.filter(username="ts_allowed").exists()
        inv_row.refresh_from_db()
        assert inv_row.uses == 1


@override_settings(
    TURNSTILE_SITE_KEY="1x00000000000000000000AA",
    TURNSTILE_SECRET_KEY="1x0000000000000000000000000000000AA",
    TURNSTILE_HOSTNAMES=("testserver",),
    TURNSTILE_ENABLED=True,
    INVITATION_CODE_KEYS={1: "turnstile-test-invitation-code-key!"},
    INVITATION_EMAIL_KEYS={1: "turnstile-test-invitation-email-key!"},
)
def test_turnstile_trade_topic_gates_lv1_and_skips_lv2():
    group = Group.objects.create(slug="ts-g", name="TS")
    node = Node.objects.create(group=group, slug="ts-n", name="TS Node")
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    lv1 = RegistrationService.register_email(
        username="ts_lv1", email="ts_lv1@example.test", password=PASSWORD
    )
    User.objects.filter(pk=lv1.pk).update(status=User.Status.ACTIVE, is_active=True)
    Wallet.objects.update_or_create(pk=lv1.pk, defaults={"level": 1, "experience": 60})

    lv2 = RegistrationService.register_email(
        username="ts_lv2", email="ts_lv2@example.test", password=PASSWORD
    )
    User.objects.filter(pk=lv2.pk).update(status=User.Status.ACTIVE, is_active=True)
    Wallet.objects.update_or_create(pk=lv2.pk, defaults={"level": 2, "experience": 200})

    c1 = Client()
    c1.force_login(lv1)
    assert 'data-action="topic_trade"' in c1.get(
        reverse("new-topic", args=[node.slug])
    ).content.decode("utf-8")
    with patch("apps.web.views._auth_budget", return_value=True):
        # Lv.1 posting trade without Turnstile token is blocked.
        resp1 = c1.post(
            reverse("new-topic", args=[node.slug]),
            {"title": "Sell Lv1", "kind": "TRADE_SELL", "body_md": "test"},
        )
        assert resp1.status_code == 400

    c2 = Client()
    c2.force_login(lv2)
    assert 'data-action="topic_trade"' not in c2.get(
        reverse("new-topic", args=[node.slug])
    ).content.decode("utf-8")
    with patch("apps.web.views._auth_budget", return_value=True):
        resp2 = c2.post(
            reverse("new-topic", args=[node.slug]),
            {"title": "Sell Lv2", "kind": "TRADE_SELL", "body_md": "test"},
        )
        assert resp2.status_code == 302
