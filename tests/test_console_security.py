"""Security regression tests for /console/* RBAC, reauth, SSRF, session revoke, and audit."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse

from apps.accounts.models import SecurityEvent, User
from apps.accounts.services import (
    RegistrationService,
    admin_set_account_status,
    admin_set_superuser_flag,
)
from apps.console.diagnostics import (
    LEVEL_BLOCKED,
    LEVEL_CREDENTIAL_VERIFIED,
    LEVEL_ENDPOINT_REACHABLE,
    LEVEL_FUNCTIONAL_VERIFIED,
    run_oauth_diagnostic,
    run_smtp_diagnostic,
    run_storage_diagnostic,
    run_turnstile_diagnostic,
)
from apps.console.security import REAUTH_TS_KEY
from apps.discussions.models import Topic
from apps.economy.models import LedgerEntry
from apps.economy.services import admin_adjust_wallet
from apps.escrow.models import EscrowEvent, EscrowOrder
from apps.moderation.models import RoleGrant
from apps.nodes.models import Group, Node
from apps.siteconfig.models import ChangeLog, IntegrationConfig, RegistrationPolicy, SiteSettings
from apps.siteconfig.services import update_integration_config
from common.net_safety import ALLOWED_SMTP_PORTS, PinnedSMTP, validate_outbound_target

pytestmark = pytest.mark.django_db
PASSWORD = "console-sec-password-921!"

CONSOLE_GET_ROUTES = (
    ("console:dashboard", {}),
    ("console:reauth", {}),
    ("console:settings", {}),
    ("console:security", {}),
    ("console:oauth", {}),
    ("console:email", {}),
    ("console:users", {}),
    ("console:economy", {}),
    ("console:nodes", {}),
    ("console:topics", {}),
    ("console:replies", {}),
    ("console:reports", {}),
    ("console:escrow", {}),
    ("console:lotteries", {}),
    ("console:media", {}),
    ("console:announcements", {}),
    ("console:directory", {}),
    ("console:audit", {}),
    ("console:system", {}),
)


def _active_superuser(username="secsu", email="secsu@example.test") -> User:
    u = User.objects.create_superuser(username=username, email=email, password=PASSWORD)
    User.objects.filter(pk=u.pk).update(status=User.Status.ACTIVE, is_active=True)
    u.refresh_from_db()
    return u


def _active_user(username="secmem", email="secmem@example.test") -> User:
    pol, _ = RegistrationPolicy.objects.get_or_create(pk=1)
    prev_mode, prev_flag = pol.mode, pol.email_signup_enabled
    RegistrationPolicy.objects.filter(pk=1).update(mode="OPEN", email_signup_enabled=True)
    try:
        u = RegistrationService.register_email(
            username=username, email=email, password=PASSWORD
        )
    finally:
        RegistrationPolicy.objects.filter(pk=1).update(
            mode=prev_mode, email_signup_enabled=prev_flag
        )
    User.objects.filter(pk=u.pk).update(status=User.Status.ACTIVE, is_active=True)
    u.refresh_from_db()
    return u


def test_all_console_routes_reject_anonymous_member_site_mod_and_suspended_su():
    member = _active_user("plainmem", "plainmem@example.test")
    mod = _active_user("sitemod", "sitemod@example.test")
    RoleGrant.objects.create(
        user=mod, role="MODERATOR", scope_type="SITE", granted_by=mod
    )
    suspended_su = _active_superuser("suspsu", "suspsu@example.test")
    User.objects.filter(pk=suspended_su.pk).update(
        status=User.Status.SUSPENDED, is_active=False
    )
    suspended_su.refresh_from_db()

    all_routes = list(CONSOLE_GET_ROUTES) + [("console:user-detail", {"user_id": member.pk})]

    anon = Client()
    for name, kwargs in all_routes:
        url = reverse(name, kwargs=kwargs)
        resp = anon.get(url)
        assert resp.status_code == 302, url
        assert reverse("login") in resp["Location"]

    for denied_user in (member, mod):
        c = Client()
        c.force_login(denied_user)
        for name, kwargs in all_routes:
            url = reverse(name, kwargs=kwargs)
            resp = c.get(url)
            assert resp.status_code == 403, f"{denied_user.username} accessed {url}"

    c_susp = Client()
    c_susp.force_login(suspended_su)
    for name, kwargs in all_routes:
        url = reverse(name, kwargs=kwargs)
        resp = c_susp.get(url)
        assert resp.status_code == 302, f"suspended_su not kicked on {url}"
        assert reverse("login") in resp["Location"]

    assert ChangeLog.objects.filter(
        subject="console_access_denied", actor=member
    ).exists()


def test_reauth_enforcement_ttl_and_csrf_protection():
    su = _active_superuser("reauthsu", "reauthsu@example.test")
    SiteSettings.objects.get_or_create(pk=1)
    IntegrationConfig.objects.get_or_create(pk=1)
    RegistrationPolicy.objects.get_or_create(pk=1)

    c = Client(enforce_csrf_checks=True)
    c.force_login(su)

    # Without CSRF token, POST returns 403.
    csrf_resp = c.post(reverse("console:settings"), {"site_name": "NoCSRF"})
    assert csrf_resp.status_code == 403

    # Fetch form to obtain valid CSRF token, then submit without recent reauth -> 403.
    c_no_csrf = Client()
    c_no_csrf.force_login(su)
    unreauth = c_no_csrf.post(
        reverse("console:settings"),
        {
            "action": "save",
            "site_name": "BlockedWithoutReauth",
            "site_description": "Desc",
            "reason": "Test no reauth",
            "version": 1,
        },
    )
    assert unreauth.status_code == 403

    # Reauth via /console/reauth/ grants 15-minute window; failed reauth never logs LOGIN_SUCCEEDED.
    before_login_events = SecurityEvent.objects.filter(
        user=su, kind=SecurityEvent.Kind.LOGIN_SUCCEEDED
    ).count()
    bad_reauth = c_no_csrf.post(reverse("console:reauth"), {"password": "wrong-password"})
    assert bad_reauth.status_code == 403
    assert (
        SecurityEvent.objects.filter(user=su, kind=SecurityEvent.Kind.LOGIN_SUCCEEDED).count()
        == before_login_events
    )
    assert ChangeLog.objects.filter(actor=su, subject="console_reauth_failed").exists()

    ok_reauth = c_no_csrf.post(
        reverse("console:reauth"),
        {"password": PASSWORD, "next": reverse("console:settings")},
    )
    assert ok_reauth.status_code == 302
    assert ok_reauth["Location"] == reverse("console:settings")

    resp_ok = c_no_csrf.post(
        reverse("console:settings"),
        {
            "action": "save",
            "site_name": "AllowedAfterReauth",
            "site_description": "Updated safely",
            "reason": "Valid reauth",
            "version": 1,
        },
    )
    assert resp_ok.status_code == 200
    assert SiteSettings.objects.get(pk=1).site_name == "AllowedAfterReauth"

    # Expired reauth window returns 403.
    sess = c_no_csrf.session
    sess[REAUTH_TS_KEY] = sess[REAUTH_TS_KEY] - 1200
    sess.save()
    expired_resp = c_no_csrf.post(
        reverse("console:settings"),
        {
            "action": "save",
            "site_name": "ExpiredAttempt",
            "site_description": "Desc",
            "reason": "Expired window",
            "version": 2,
        },
    )
    assert expired_resp.status_code == 403


def test_last_superuser_protection_and_real_force_logout():
    only_su = _active_superuser("lastsu", "lastsu@example.test")
    member = _active_user("victimm", "victimm@example.test")
    c_admin = Client()
    c_admin.force_login(only_su)

    with pytest.raises(ValidationError):
        admin_set_superuser_flag(
            actor_id=only_su.pk,
            target_user_id=only_su.pk,
            enabled=False,
            reason="Cannot demote sole superuser",
        )
    with pytest.raises(ValidationError):
        admin_set_account_status(
            actor_id=only_su.pk,
            target_user_id=only_su.pk,
            status=User.Status.SUSPENDED,
            reason="Cannot suspend sole superuser",
        )

    # Real session revocation: authenticated member client loses session on next request.
    c_member = Client()
    c_member.force_login(member)
    profile_url = reverse("member-profile", kwargs={"user_id": member.pk})
    assert "退出" in c_member.get(profile_url).content.decode("utf-8")

    c_admin.post(reverse("console:reauth"), {"password": PASSWORD})
    resp = c_admin.post(
        reverse("console:user-detail", kwargs={"user_id": member.pk}),
        {"action": "force_logout", "reason": "Revoke compromised session"},
    )
    assert resp.status_code == 200
    assert "退出" not in c_member.get(profile_url).content.decode("utf-8")
    assert ChangeLog.objects.filter(subject="force_logout", actor=only_su).exists()


def test_ssrf_and_dns_rebinding_protection_in_diagnostics():
    for forbidden_host in (
        "127.0.0.1",
        "localhost",
        "169.254.169.254",
        "10.0.0.5",
        "192.168.1.10",
        "172.16.0.5",
        "::1",
    ):
        ok, err, ip = validate_outbound_target(
            forbidden_host, 587, allowed_ports=ALLOWED_SMTP_PORTS
        )
        assert ok is False, forbidden_host
        assert ip is None
        assert err

    # Disallowed port rejected before DNS resolution.
    ok_port, _, _ = validate_outbound_target(
        "smtp.example.com", 80, allowed_ports=ALLOWED_SMTP_PORTS
    )
    assert ok_port is False

    # IPv4-mapped IPv6 bypass and DNS rebinding both blocked.
    ok_v6, _, _ = validate_outbound_target(
        "::ffff:127.0.0.1", 587, allowed_ports=ALLOWED_SMTP_PORTS
    )
    assert ok_v6 is False

    with patch(
        "common.net_safety.socket.getaddrinfo",
        return_value=[(2, 1, 6, "", ("10.20.30.40", 587))],
    ):
        ok_dns, err_dns, _ = validate_outbound_target(
            "rebind.attacker.example", 587, allowed_ports=ALLOWED_SMTP_PORTS
        )
        assert ok_dns is False
        assert "SSRF" in err_dns or "内网" in err_dns


def test_no_secret_leak_in_console_html_or_audit_and_headers(monkeypatch):
    su = _active_superuser("leaksu", "leaksu@example.test")
    c = Client()
    c.force_login(su)
    c.post(reverse("console:reauth"), {"password": PASSWORD})

    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "super-secret-turnstile-999")
    monkeypatch.setenv("SMTP_PASSWORD", "super-secret-smtp-888")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "super-secret-github-777")
    with override_settings(
        TURNSTILE_SECRET_KEY="super-secret-turnstile-999",
        EMAIL_HOST_PASSWORD="super-secret-smtp-888",
        SMTP_ALLOWED_HOSTS=("smtp.example.org",),
    ):
        update_integration_config(
            actor=su,
            reason="Store non-secret IDs only",
            turnstile_enabled=True,
            turnstile_site_key="0xPUBLICSITE",
            turnstile_hostnames="example.com",
            github_oauth_enabled=True,
            github_client_id="gh-public-id",
            smtp_enabled=True,
            smtp_host="smtp.example.org",
            smtp_port=587,
        )
        for route_name in (
            "console:dashboard",
            "console:security",
            "console:oauth",
            "console:email",
            "console:audit",
            "console:system",
        ):
            resp = c.get(reverse(route_name))
            assert resp.status_code == 200
            assert resp["Referrer-Policy"] == "same-origin"
            assert "no-store" in resp["Cache-Control"]
            body = resp.content.decode("utf-8")
            assert "super-secret-turnstile-999" not in body
            assert "super-secret-smtp-888" not in body
            assert "super-secret-github-777" not in body

    for entry in ChangeLog.objects.all():
        serialized = repr(entry.old_values) + repr(entry.new_values)
        assert "super-secret-turnstile-999" not in serialized
        assert "super-secret-smtp-888" not in serialized
        assert "super-secret-github-777" not in serialized


def test_legacy_manage_endpoints_and_admin_adjust_wallet_guards():
    su = _active_superuser("legsu", "legsu@example.test")
    member = _active_user("legmem", "legmem@example.test")
    RegistrationPolicy.objects.get_or_create(pk=1)
    grp, _ = Group.objects.get_or_create(slug="sec-g", defaults={"name": "Sec"})
    Node.objects.get_or_create(slug="sec-n", defaults={"group": grp, "name": "SecN"})

    mc = Client()
    mc.force_login(member)
    assert mc.get(reverse("manage-registration")).status_code == 403
    assert mc.get(reverse("manage-invitations")).status_code == 403

    sc = Client()
    sc.force_login(su)
    reg_resp = sc.get(reverse("manage-registration"))
    assert reg_resp.status_code == 200
    assert reg_resp["Referrer-Policy"] == "same-origin"
    assert "no-store" in reg_resp["Cache-Control"]

    # Service-layer non-superuser check & bounds on admin_adjust_wallet.
    with pytest.raises(PermissionDenied):
        admin_adjust_wallet(
            actor=member,
            target_user_id=member.pk,
            delta_drumsticks=10,
            delta_experience=0,
            reason="Illegal direct adjustment",
            idempotency_key="bad-1",
        )
    with pytest.raises(ValidationError):
        admin_adjust_wallet(
            actor=su,
            target_user_id=member.pk,
            delta_drumsticks=-9999999,
            delta_experience=0,
            reason="Exceeds safety limit",
            idempotency_key="bad-2",
        )

    # Legacy manage-announcements/directory & diagnostic POSTs require reauth.
    unreauth_su = Client()
    unreauth_su.force_login(su)
    assert (
        unreauth_su.post(
            reverse("manage-announcements"), {"title": "Bypass", "body_md": "test"}
        ).status_code
        == 403
    )
    assert (
        unreauth_su.post(
            reverse("manage-directory"),
            {"kind": "PARTNER", "title": "Bypass", "url": "https://example.com"},
        ).status_code
        == 403
    )
    assert (
        unreauth_su.post(reverse("console:security"), {"action": "test_turnstile"}).status_code
        == 403
    )
    assert (
        unreauth_su.post(reverse("console:media"), {"action": "scan_orphans"}).status_code
        == 403
    )

    # Invalid EscrowPolicyVersion bounds return 400 cleanly instead of IntegrityError 500.
    unreauth_su.post(reverse("console:reauth"), {"password": PASSWORD})
    bad_esc = unreauth_su.post(
        reverse("console:escrow"),
        {"reason": "Bad hours", "default_inspection_hours": 999},
    )
    assert bad_esc.status_code == 400


def test_pinned_smtp_connects_to_resolved_ip_with_original_sni_hostname():
    dialed = []

    class _FakeSock:
        def settimeout(self, t):
            pass

        def makefile(self, *args, **kwargs):
            return self

        def readline(self, *args, **kwargs):
            return b"220 smtp.example.org ESMTP\r\n"

        def sendall(self, data):
            pass

        def close(self):
            pass

    def _fake_create_conn(addr, timeout=None, source_address=None):
        dialed.append(addr)
        return _FakeSock()

    with patch("common.net_safety.socket.create_connection", side_effect=_fake_create_conn):
        client = PinnedSMTP(
            "smtp.example.org",
            587,
            pinned_ip="93.184.216.34",
            orig_host="smtp.example.org",
            timeout=3,
        )
        assert dialed == [("93.184.216.34", 587)]
        assert client._orig_host == "smtp.example.org"
        with patch("smtplib.SMTP.starttls", return_value=(220, b"Ready")) as m_tls:
            client.starttls()
            assert m_tls.called
            assert client._host == "smtp.example.org"
            assert m_tls.call_args.kwargs["context"].check_hostname is True
        client.sock.close()


def test_diagnostic_four_level_semantics_no_false_ready(monkeypatch):
    su = _active_superuser("diagsu", "diagsu@example.test")
    req = RequestFactory().get("/console/oauth/")

    # 1. Turnstile: invalid-input-secret must report ENDPOINT_REACHABLE (ok=False), not READY.
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "bad-secret")
    with (
        override_settings(TURNSTILE_ENABLED=True, TURNSTILE_SITE_KEY="0xSITE"),
        patch(
            "apps.console.diagnostics.pinned_https_request",
            return_value=(
                200,
                b'{"success":false,"error-codes":["invalid-input-secret"]}',
                "1.1.1.1",
            ),
        ),
    ):
        r_bad_ts = run_turnstile_diagnostic(actor=su)
        assert r_bad_ts["ok"] is False
        assert r_bad_ts["level"] == LEVEL_ENDPOINT_REACHABLE

    with (
        override_settings(TURNSTILE_ENABLED=True, TURNSTILE_SITE_KEY="0xSITE"),
        patch(
            "apps.console.diagnostics.pinned_https_request",
            return_value=(
                200,
                b'{"success":false,"error-codes":["invalid-input-response"]}',
                "1.1.1.1",
            ),
        ),
    ):
        r_ok_ts = run_turnstile_diagnostic(actor=su)
        assert r_ok_ts["ok"] is True
        assert r_ok_ts["level"] == LEVEL_CREDENTIAL_VERIFIED

    # 2. OAuth: never falsely claims CREDENTIAL_VERIFIED without browser round-trip.
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "gh-sec-diag")
    with (
        override_settings(
            SOCIALACCOUNT_PROVIDERS={
                "github": {"APP": {"client_id": "gh-cid", "secret": "gh-sec-diag"}}
            }
        ),
        patch(
            "apps.console.diagnostics.pinned_https_request",
            return_value=(200, b"{}", "140.82.114.6"),
        ),
    ):
        r_oauth = run_oauth_diagnostic(actor=su, provider="github", request=req)
        assert r_oauth["ok"] is True
        assert r_oauth["level"] == LEVEL_ENDPOINT_REACHABLE

    # 3. SMTP: unauthorized host -> BLOCKED; real send -> FUNCTIONAL_VERIFIED.
    IntegrationConfig.objects.update_or_create(
        pk=1,
        defaults={
            "smtp_enabled": True,
            "smtp_host": "rogue.smtp.example",
            "smtp_port": 587,
            "smtp_user": "u",
        },
    )
    with override_settings(EMAIL_HOST_PASSWORD="pw", SMTP_ALLOWED_HOSTS=("trusted.smtp.example",)):
        r_blk = run_smtp_diagnostic(actor=su)
        assert r_blk["ok"] is False
        assert r_blk["level"] == LEVEL_BLOCKED

    # 4. Storage: local storage explicitly states it is NOT Cloudflare R2.
    r_st = run_storage_diagnostic(actor=su)
    assert r_st["ok"] is True
    assert r_st["level"] == LEVEL_FUNCTIONAL_VERIFIED
    assert "未启用 Cloudflare R2" in r_st["summary"]


def test_append_only_database_triggers_block_update_and_delete():
    su = _active_superuser("trigsu", "trigsu@example.test")
    member = _active_user("trigmem", "trigmem@example.test")
    grp, _ = Group.objects.get_or_create(slug="trig-g", defaults={"name": "TrigG"})
    node, _ = Node.objects.get_or_create(slug="trig-n", defaults={"group": grp, "name": "TrigN"})
    topic = Topic.objects.create(
        node=node, author=su, title="Trigger topic", kind=Topic.Kind.TRADE_SELL, body_md="body"
    )
    order = EscrowOrder.objects.create(
        order_no="BM-ESC-TRIG-001",
        topic=topic,
        seller=su,
        buyer=member,
        amount_cents=10000,
    )

    cl = ChangeLog.objects.create(
        actor=su, subject="trigger_test", old_values={}, new_values={"x": 1}, reason="initial"
    )
    ev = EscrowEvent.objects.create(
        order=order, actor=su, action=EscrowEvent.Action.CREATED, to_status="PENDING_ACCEPT"
    )
    le = LedgerEntry.objects.create(
        user=member,
        kind=LedgerEntry.Kind.ADMIN_ADJUST,
        delta_drumsticks=10,
        delta_experience=0,
        balance_after=10,
        idempotency_key="trig-ledger-1",
    )

    for qs, field, val in (
        (ChangeLog.objects.filter(pk=cl.pk), "reason", "tampered"),
        (EscrowEvent.objects.filter(pk=ev.pk), "note", "tampered"),
        (LedgerEntry.objects.filter(pk=le.pk), "delta_drumsticks", 9999),
    ):
        with pytest.raises(DatabaseError, match="append-only"):
            with transaction.atomic():
                qs.update(**{field: val})
        with pytest.raises(DatabaseError, match="append-only"):
            with transaction.atomic():
                qs.delete()

    # Valid FK ON DELETE SET NULL on ChangeLog.actor remains allowed without mutating payload.
    ChangeLog.objects.filter(pk=cl.pk).update(actor=None)
    cl.refresh_from_db()
    assert cl.actor_id is None

    # GUC flag alone MUST fail closed unless session_user belongs to bytemoot_audit_maintenance.
    with pytest.raises(DatabaseError, match="append-only"):
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                cur.execute(
                    "DELETE FROM siteconfig_change_log WHERE id = %s",
                    [cl.pk],
                )

    # Grant real bytemoot_audit_maintenance membership, then verify controlled maintenance succeeds.
    with connection.cursor() as cur:
        cur.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_roles WHERE rolname = 'bytemoot_audit_maintenance'
                ) THEN
                    CREATE ROLE bytemoot_audit_maintenance
                        NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
                END IF;
                EXECUTE format('GRANT bytemoot_audit_maintenance TO %I', session_user);
            END
            $$;
            """
        )
    try:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
            ChangeLog.objects.filter(pk=cl.pk).delete()
        assert not ChangeLog.objects.filter(pk=cl.pk).exists()
    finally:
        with connection.cursor() as cur:
            cur.execute(
                """
                DO $$
                BEGIN
                    EXECUTE format('REVOKE bytemoot_audit_maintenance FROM %I', session_user);
                EXCEPTION WHEN undefined_object THEN NULL;
                END
                $$;
                """
            )
