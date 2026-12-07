"""Tests for ADR-034 layered runtime config, cache invalidation, and fail-closed gates."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from allauth.socialaccount.models import SocialAccount
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import get_connection
from django.core.management import call_command
from django.db import DatabaseError
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from redis.exceptions import RedisError

from apps.accounts.models import User
from apps.accounts.oauth_views import _configured
from apps.accounts.services import RegistrationService
from apps.accounts.social_adapter import ClosedSocialAccountAdapter
from apps.accounts.turnstile import turnstile_enabled, verify_turnstile_token
from apps.notifications.mail import MailService
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog, IntegrationConfig, RegistrationPolicy, SiteSettings
from apps.siteconfig.runtime import (
    RUNTIME_EPOCH_KEY,
    RUNTIME_SNAP_PREFIX,
    STATE_DISABLED,
    STATE_MISCONFIGURED,
    STATE_READY,
    STATE_UNAVAILABLE,
    STATE_UNCONFIGURED,
    effective_oauth_providers,
    effective_smtp_config,
    effective_turnstile_config,
    invalidate_runtime_config_cache,
    oauth_provider_status,
)
from apps.siteconfig.secrets import get_secret_raw_for_integration, inspect_secret
from apps.siteconfig.services import (
    PolicyConflict,
    rollback_site_settings,
    update_integration_config,
    update_site_settings,
)

pytestmark = pytest.mark.django_db
PASSWORD = "runtime-cfg-password-921!"


def _make_superuser(username="rtadmin", email="rtadmin@example.test") -> User:
    user = User.objects.create_superuser(username=username, email=email, password=PASSWORD)
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    user.refresh_from_db()
    return user


def _make_member(username: str, email: str) -> User:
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


def test_secret_provider_never_exposes_plaintext(monkeypatch):
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "cf-secret-should-never-echo-xyz")
    st = inspect_secret(
        "TURNSTILE_SECRET_KEY",
        category="INTEGRATION",
        label="Turnstile",
        setting_name="TURNSTILE_SECRET_KEY",
    )
    assert st.present is True
    assert st.source == "ENV"
    assert "cf-secret-should-never-echo-xyz" not in repr(st)
    assert get_secret_raw_for_integration(
        "TURNSTILE_SECRET_KEY", setting_name="TURNSTILE_SECRET_KEY"
    ) == ("cf-secret-should-never-echo-xyz")


def test_turnstile_precedence_and_all_five_states(monkeypatch):
    invalidate_runtime_config_cache()
    admin = _make_superuser()
    IntegrationConfig.objects.get_or_create(pk=1)

    with override_settings(
        TURNSTILE_ENABLED=False,
        TURNSTILE_SITE_KEY="0xDEPLOY",
        TURNSTILE_SECRET_KEY="sec-deploy",
    ):
        cfg = effective_turnstile_config()
        assert cfg.status == STATE_DISABLED
        assert cfg.enabled is False
        assert cfg.source == "DEPLOY_OVERRIDE"

    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    with override_settings(
        TURNSTILE_ENABLED=None,
        TURNSTILE_SITE_KEY="",
        TURNSTILE_SECRET_KEY="",
        DEBUG=False,
    ):
        invalidate_runtime_config_cache()
        IntegrationConfig.objects.filter(pk=1).update(
            turnstile_enabled=True,
            turnstile_site_key="0xDBSITE",
            turnstile_hostnames="example.com",
        )
        cfg = effective_turnstile_config()
        assert cfg.status == STATE_UNCONFIGURED
        assert cfg.enabled is False

    with override_settings(
        TURNSTILE_ENABLED=None,
        TURNSTILE_SITE_KEY="",
        TURNSTILE_SECRET_KEY="sec-ready",
        DEBUG=False,
    ):
        invalidate_runtime_config_cache()
        IntegrationConfig.objects.filter(pk=1).update(
            turnstile_enabled=True,
            turnstile_site_key="",
            turnstile_hostnames="example.com",
        )
        assert effective_turnstile_config().status == STATE_MISCONFIGURED

        invalidate_runtime_config_cache()
        update_integration_config(
            actor=admin,
            reason="Set valid hostname and site key",
            turnstile_enabled=True,
            turnstile_site_key="0xREADY",
            turnstile_hostnames="bytemoot.example",
        )
        cfg = effective_turnstile_config()
        assert cfg.status == STATE_READY
        assert cfg.enabled is True
        assert cfg.site_key == "0xREADY"
        assert turnstile_enabled() is True


def test_turnstile_db_outage_fails_closed_when_deploy_active():
    invalidate_runtime_config_cache()
    with (
        override_settings(
            TURNSTILE_ENABLED=None,
            TURNSTILE_SITE_KEY="0xDEPLOYSAFE",
            TURNSTILE_SECRET_KEY="sec-deploy-safe",
        ),
        patch(
            "apps.siteconfig.runtime.SiteSettings.objects.filter",
            side_effect=DatabaseError("db down"),
        ),
    ):
        cfg = effective_turnstile_config()
        assert cfg.status == STATE_UNAVAILABLE
        assert cfg.enabled is True
        assert cfg.source == "FAIL_CLOSED_DEPLOY"
        assert turnstile_enabled() is True


def test_site_settings_optimistic_lock_rollback_and_cache_invalidation():
    invalidate_runtime_config_cache()
    admin = _make_superuser("ssadmin", "ssadmin@example.test")
    s1 = update_site_settings(
        actor=admin,
        reason="Initial brand",
        site_name="ByteMoot v1",
        site_description="First desc",
        site_keywords="linux,vps",
        footer_notice="Draft notice",
        legal_version="v1.1-draft",
        robots_indexing_enabled=False,
    )
    assert s1.site_name == "ByteMoot v1"

    with pytest.raises(PolicyConflict):
        update_site_settings(
            actor=admin,
            reason="Stale version",
            expected_version=s1.version - 1,
            site_name="Should fail",
            site_description="Should fail",
        )

    s2 = update_site_settings(
        actor=admin,
        reason="Second brand",
        expected_version=s1.version,
        site_name="ByteMoot v2",
        site_description="Second desc",
    )
    assert s2.site_name == "ByteMoot v2"
    log_entry = ChangeLog.objects.filter(subject="site_settings").order_by("-id").first()
    assert log_entry is not None

    rolled = rollback_site_settings(
        actor=admin,
        changelog_id=log_entry.pk,
        reason="Revert back to v1",
        expected_version=s2.version,
    )
    assert rolled.site_name == "ByteMoot v1"

    non_admin = _make_member("plainuser", "plainuser@example.test")
    with pytest.raises(PermissionDenied):
        update_site_settings(
            actor=non_admin,
            reason="Unauthorized attempt",
            site_name="Hacked",
            site_description="Hacked",
        )


def test_smtp_runtime_override_and_dynamic_connection():
    invalidate_runtime_config_cache()
    admin = _make_superuser("smtpadmin", "smtpadmin@example.test")
    with override_settings(
        EMAIL_HOST="localhost",
        EMAIL_HOST_USER="",
        EMAIL_HOST_PASSWORD="smtp-secret-value",
        SMTP_ALLOWED_HOSTS=("smtp.example.net",),
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ):
        update_integration_config(
            actor=admin,
            reason="Enable runtime SMTP host",
            smtp_enabled=True,
            smtp_host="smtp.example.net",
            smtp_port=587,
            smtp_user="mailer@example.net",
            smtp_use_tls=True,
            smtp_use_ssl=False,
            smtp_from_email="ByteMoot <mailer@example.net>",
        )
        smtp_cfg = effective_smtp_config()
        assert smtp_cfg.status == STATE_READY
        assert smtp_cfg.db_override is True
        assert smtp_cfg.credential_authorized is True
        assert smtp_cfg.host == "smtp.example.net"

        dummy_conn = get_connection("django.core.mail.backends.locmem.EmailBackend")
        with (
            patch(
                "apps.notifications.mail.validate_outbound_target",
                return_value=(True, "", "93.184.216.34"),
            ),
            patch("apps.notifications.mail.get_connection", return_value=dummy_conn) as m_conn,
        ):
            MailService.send_login_code("user@example.test", "123456")
            assert m_conn.called is True


def test_oauth_runtime_list_apps_and_disable_preserves_existing_identities(monkeypatch):
    invalidate_runtime_config_cache()
    admin = _make_superuser("oadmin", "oadmin@example.test")
    member = _make_member("ghlinked", "ghlinked@example.test")
    SocialAccount.objects.create(user=member, provider="github", uid="99887766")

    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "gh-secret-runtime-123")
    update_integration_config(
        actor=admin,
        reason="Configure GitHub OAuth",
        github_oauth_enabled=True,
        github_client_id="gh-client-runtime-abc",
    )
    invalidate_runtime_config_cache()
    providers = effective_oauth_providers()
    assert "github" in providers
    assert providers["github"]["APP"]["client_id"] == "gh-client-runtime-abc"

    adapter = ClosedSocialAccountAdapter()
    apps = adapter.list_apps(None, provider="github")
    assert len(apps) == 1
    assert apps[0].client_id == "gh-client-runtime-abc"

    # Turning provider off blocks new start flow (404) while keeping bound SocialAccount intact.
    update_integration_config(
        actor=admin,
        reason="Disable GitHub OAuth starts",
        github_oauth_enabled=False,
        github_client_id="gh-client-runtime-abc",
    )
    invalidate_runtime_config_cache()
    assert oauth_provider_status("github")["status"] == STATE_DISABLED
    assert SocialAccount.objects.filter(user=member, provider="github").exists()
    c = Client()
    resp = c.get(reverse("oauth-start", kwargs={"provider": "github"}))
    assert resp.status_code == 404


def test_maintenance_mode_blocks_members_allows_active_superuser_console():
    invalidate_runtime_config_cache()
    admin = _make_superuser("maintadmin", "maintadmin@example.test")
    member = _make_member("maintmember", "maintmember@example.test")
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})
    update_site_settings(
        actor=admin,
        reason="Enter planned maintenance",
        site_name="ByteMoot",
        site_description="Maint mode test",
        maintenance_mode=True,
    )

    with override_settings(CHECK_SITE_MAINTENANCE=True):
        guest = Client()
        assert guest.get(reverse("home")).status_code == 503
        assert guest.get(reverse("login")).status_code == 200

        m_client = Client()
        m_client.force_login(member)
        assert m_client.get(reverse("home")).status_code == 503

        a_client = Client()
        a_client.force_login(admin)
        assert a_client.get(reverse("console:dashboard")).status_code == 200
        assert a_client.get(reverse("home")).status_code == 503


def test_turnstile_db_without_env_site_key_and_misconfigured_fail_closed(monkeypatch):
    invalidate_runtime_config_cache()
    admin = _make_superuser("tsadmin", "tsadmin@example.test")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "cf-secret-only")
    with override_settings(TURNSTILE_ENABLED=None, TURNSTILE_SITE_KEY="", DEBUG=False):
        update_integration_config(
            actor=admin,
            reason="DB site key with deploy secret only",
            turnstile_enabled=True,
            turnstile_site_key="0xDBONLY",
            turnstile_hostnames="example.com",
        )
        invalidate_runtime_config_cache()
        cfg = effective_turnstile_config()
        assert cfg.status == STATE_READY
        assert cfg.enabled is True

        # Production misconfiguration fails closed inside verify_turnstile_token.
        IntegrationConfig.objects.filter(pk=1).update(turnstile_site_key="")
        invalidate_runtime_config_cache()
        req = RequestFactory().post("/accounts/login/")
        ok, err = verify_turnstile_token(req, expected_action="login")
        assert ok is False
        assert err


def test_oauth_deploy_precedence_independent_providers_and_db_inflight_callback(monkeypatch):
    invalidate_runtime_config_cache()
    admin = _make_superuser("oapadmin", "oapadmin@example.test")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "g-sec-1")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "gh-sec-1")

    with override_settings(
        SOCIALACCOUNT_PROVIDERS={
            "google": {"APP": {"client_id": "deploy-g-cid", "secret": "g-sec-1"}}
        }
    ):
        update_integration_config(
            actor=admin,
            reason="Enable GitHub in DB while Google is deployed",
            github_oauth_enabled=True,
            github_client_id="db-gh-cid",
        )
        invalidate_runtime_config_cache()
        providers = effective_oauth_providers()
        assert "google" in providers
        assert providers["google"]["APP"]["client_id"] == "deploy-g-cid"
        assert "github" in providers
        assert providers["github"]["APP"]["client_id"] == "db-gh-cid"

        # Disable DB-only GitHub: start returns 404, but allow_inflight callback succeeds.
        update_integration_config(
            actor=admin,
            reason="Disable GitHub starts",
            github_oauth_enabled=False,
            github_client_id="db-gh-cid",
        )
        invalidate_runtime_config_cache()
        assert "github" not in effective_oauth_providers()
        _configured("github", allow_inflight=True)
        cb_req = RequestFactory().get("/accounts/github/login/callback/")
        apps = ClosedSocialAccountAdapter().list_apps(cb_req, provider="github")
        assert len(apps) == 1
        assert apps[0].client_id == "db-gh-cid"


def test_smtp_host_change_blocks_deploy_password_exfiltration():
    invalidate_runtime_config_cache()
    admin = _make_superuser("smtphostsu", "smtphostsu@example.test")
    with override_settings(
        EMAIL_HOST="trusted.smtp.example",
        EMAIL_HOST_PASSWORD="deploy-smtp-secret-xyz",
        SMTP_ALLOWED_HOSTS=("trusted.smtp.example",),
    ):
        with pytest.raises(ValidationError, match="SMTP_ALLOWED_HOSTS"):
            update_integration_config(
                actor=admin,
                reason="Attempt pointing SMTP to unauthorized host",
                smtp_enabled=True,
                smtp_host="evil.relay.example",
                smtp_port=587,
                smtp_user="attacker",
            )

        # Even if DB is altered directly, runtime and MailService block credential exfiltration.
        IntegrationConfig.objects.update_or_create(
            pk=1,
            defaults={
                "smtp_enabled": True,
                "smtp_host": "evil.relay.example",
                "smtp_port": 587,
                "smtp_user": "mailer",
            },
        )
        invalidate_runtime_config_cache()
        cfg = effective_smtp_config()
        assert cfg.status == STATE_MISCONFIGURED
        assert cfg.credential_authorized is False
        with pytest.raises(RuntimeError, match="SMTP_ALLOWED_HOSTS"):
            MailService.send_login_code("victim@example.test", "112233")


def test_mail_service_enforces_ssrf_and_pinned_ip_on_normal_delivery():
    invalidate_runtime_config_cache()
    admin = _make_superuser("mailpinadmin", "mailpinadmin@example.test")
    with override_settings(
        EMAIL_HOST="smtp.example.org",
        EMAIL_HOST_PASSWORD="real-smtp-password",
        SMTP_ALLOWED_HOSTS=("smtp.example.org",),
        EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
        DEBUG=False,
    ):
        update_integration_config(
            actor=admin,
            reason="Authorized SMTP host",
            smtp_enabled=True,
            smtp_host="smtp.example.org",
            smtp_port=587,
            smtp_user="noreply@example.org",
            smtp_use_tls=True,
            smtp_use_ssl=False,
        )
        # Rebinding DNS to 10.0.0.1 is rejected on normal MailService delivery.
        with patch(
            "common.net_safety.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("10.0.0.1", 587))],
        ):
            with pytest.raises(RuntimeError, match="SSRF|内网|安全策略"):
                MailService.send_login_code("user@example.test", "654321")

        # Valid global IP pins connection IP to PinnedSMTPEmailBackend.
        with (
            patch(
                "common.net_safety.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("93.184.216.34", 587))],
            ),
            patch("apps.notifications.mail.PinnedSMTPEmailBackend") as m_backend,
        ):
            m_backend.return_value.send_messages.return_value = 1
            MailService.send_login_code("user@example.test", "654321")
            assert m_backend.called
            assert m_backend.call_args.kwargs["pinned_ip"] == "93.184.216.34"
            assert m_backend.call_args.kwargs["host"] == "smtp.example.org"


def test_runtime_config_epoch_prevents_stale_cache_overwrite_race():
    invalidate_runtime_config_cache()
    _make_superuser("epochsu", "epochsu@example.test")
    IntegrationConfig.objects.update_or_create(
        pk=1, defaults={"turnstile_enabled": False, "turnstile_site_key": ""}
    )
    invalidate_runtime_config_cache()

    orig_first = SiteSettings.objects.filter
    raced = {"done": False}

    def _concurrent_write(*args, **kwargs):
        if not raced["done"]:
            raced["done"] = True
            # Worker B enables Turnstile & bumps epoch while Worker A is reading DB.
            with override_settings(TURNSTILE_SECRET_KEY="race-sec", DEBUG=False):
                IntegrationConfig.objects.filter(pk=1).update(
                    turnstile_enabled=True,
                    turnstile_site_key="0xNEW-RACE",
                    turnstile_hostnames="bytemoot.example",
                    version=2,
                )
                invalidate_runtime_config_cache()
        return orig_first(*args, **kwargs)

    with (
        override_settings(TURNSTILE_ENABLED=None, TURNSTILE_SECRET_KEY="race-sec", DEBUG=False),
        patch("apps.siteconfig.runtime.SiteSettings.objects.filter", side_effect=_concurrent_write),
    ):
        # Worker A must not poison cache for the new epoch with stale turnstile_enabled=False.
        effective_turnstile_config()

    cur_epoch = cache.get(RUNTIME_EPOCH_KEY)
    assert cache.get(f"{RUNTIME_SNAP_PREFIX}{cur_epoch}") is None
    with override_settings(TURNSTILE_ENABLED=None, TURNSTILE_SECRET_KEY="race-sec", DEBUG=False):
        fresh = effective_turnstile_config()
        assert fresh.enabled is True
        assert fresh.site_key == "0xNEW-RACE"


def test_runtime_config_redis_outage_falls_back_to_postgresql_realtime():
    admin = _make_superuser("redisdownsu", "redisdownsu@example.test")
    SiteSettings.objects.update_or_create(pk=1, defaults={"site_name": "PG-Truth-Name"})
    with (
        override_settings(TURNSTILE_ENABLED=None, TURNSTILE_SECRET_KEY="rd-sec", DEBUG=False),
        patch("apps.siteconfig.runtime.cache.get", side_effect=RedisError("redis down")),
        patch("apps.siteconfig.runtime.cache.add", side_effect=RedisError("redis down")),
        patch("apps.siteconfig.runtime.cache.incr", side_effect=RedisError("redis down")),
    ):
        update_integration_config(
            actor=admin,
            reason="Update during redis outage",
            turnstile_enabled=True,
            turnstile_site_key="0xPG-DIRECT",
            turnstile_hostnames="bytemoot.example",
        )
        cfg = effective_turnstile_config()
        assert cfg.enabled is True
        assert cfg.site_key == "0xPG-DIRECT"


def test_maintenance_mode_blocks_member_login_and_otp_allows_su_logout_recovery():
    invalidate_runtime_config_cache()
    admin = _make_superuser("mrecsu", "mrecsu@example.test")
    member = _make_member("mrecmem", "mrecmem@example.test")
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})
    OutboxEvent.objects.all().delete()

    call_command("set_maintenance", "on", actor=admin.username, reason="CLI maintenance test")
    with override_settings(CHECK_SITE_MAINTENANCE=True, TURNSTILE_ENABLED=False):
        c_mem = Client()
        # OTP send/page blocked (503) and queues no Outbox event.
        assert c_mem.get(reverse("login-code")).status_code == 503
        otp_post = c_mem.post(
            reverse("login-code"),
            {"action": "send", "email": member.email},
        )
        assert otp_post.status_code == 503
        assert OutboxEvent.objects.filter(event_type="account.login_code_requested.v1").count() == 0

        # Ordinary member cannot sign in during maintenance.
        mem_login = c_mem.post(
            reverse("login"),
            {"email": member.email, "password": PASSWORD},
        )
        assert mem_login.status_code == 503
        assert "_auth_user_id" not in c_mem.session

        # Logged-out superuser signs in via password and is routed to /console/, reauths, recovers.
        c_su = Client()
        su_login = c_su.post(
            reverse("login"),
            {"email": admin.email, "password": PASSWORD},
        )
        assert su_login.status_code == 302
        assert su_login["Location"] == reverse("console:dashboard")
        assert c_su.get(reverse("console:dashboard")).status_code == 200
        assert c_su.post(reverse("console:reauth"), {"password": PASSWORD}).status_code == 302
        assert (
            c_su.post(
                reverse("console:settings"),
                {
                    "action": "save",
                    "site_name": "ByteMoot",
                    "site_description": "Recovered",
                    "reason": "Restore service",
                    "version": SiteSettings.objects.get(pk=1).version,
                },
            ).status_code
            == 200
        )
        assert Client().get(reverse("home")).status_code == 200
