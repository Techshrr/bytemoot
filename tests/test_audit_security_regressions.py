"""Security, auth, upload, outbox, and SQL query regression tests for RC.4 audit fixes.

Covers F-03, F-04, F-07, F-08 (SEC-003, AUTH-022..025/029, SEC-009/STORE-001),
F-14, F-15, F-16, F-17, F-22, and F-24.
"""

from __future__ import annotations

import io
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import get_resolver, reverse
from PIL import Image
from redis.exceptions import RedisError

from apps.accounts.models import SecurityEvent, User
from apps.accounts.recovery import reset_password
from apps.accounts.services import RegistrationService, VerifiedSocialIdentity
from apps.discussions.models import Reply, Topic
from apps.moderation.services import review_report, set_node_moderator, submit_report
from apps.nodes.models import Group, Node
from apps.notifications.models import OutboxEvent
from apps.notifications.worker import process_next_registration
from apps.siteconfig.models import RegistrationPolicy, SiteSettings
from common.rate_limit import auth_budget

pytestmark = pytest.mark.django_db
PASSWORD = "local-test-correct-horse-921!"


def _create_active_user(username: str, email: str) -> User:
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(
        username=username, email=email, password=PASSWORD
    )
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    EmailAddress.objects.filter(user=user).update(verified=True)
    user.refresh_from_db()
    return user


def _make_animated_gif() -> bytes:
    buf = io.BytesIO()
    frames = [Image.new("RGB", (8, 8), (i * 80, 20, 40)) for i in range(2)]
    frames[0].save(
        buf, format="GIF", save_all=True, append_images=frames[1:], duration=50, loop=0
    )
    return buf.getvalue()


def test_sec003_regular_user_and_node_moderator_get_403_on_manage_endpoints():
    group = Group.objects.create(slug="sec-g", name="Sec")
    node = Node.objects.create(group=group, slug="sec-n", name="Sec Node")
    admin = User.objects.create_superuser("secadmin", "secadmin@example.test", PASSWORD)
    member = _create_active_user("regmember", "regmember@example.test")
    moderator = _create_active_user("nodemod", "nodemod@example.test")
    set_node_moderator(actor_id=admin.pk, user_id=moderator.pk, node_id=node.pk, enabled=True)

    for user in (member, moderator):
        c = Client()
        c.force_login(user)
        for route_name in ("manage-registration", "manage-invitations"):
            url = reverse(route_name)
            assert c.get(url).status_code == 403
            assert c.post(url, {"mode": "OPEN"}).status_code == 403


def test_auth022_029_oauth_csrf_error_param_redis_503_and_no_allauth_routes(settings):
    settings.SOCIALACCOUNT_PROVIDERS = {
        name: {"APP": {"client_id": f"fixture-{name}", "secret": "fixture-secret"}}
        for name in ("google", "github")
    }
    member = _create_active_user("csrfuser", "csrfuser@example.test")

    # CSRF enforced on oauth-start and oauth-connect POSTs.
    csrf_client = Client(enforce_csrf_checks=True)
    assert csrf_client.post(reverse("oauth-start", args=["google"]), {}).status_code == 403
    csrf_client.force_login(member)
    connect_url = reverse("oauth-connect", args=["google"])
    assert csrf_client.post(connect_url, {"password": PASSWORD}).status_code == 403

    # External ?next= is ignored; ?error=access_denied fails safely without creating accounts.
    c = Client()
    with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
        err_resp = c.get(
            reverse("google_callback"),
            {"error": "access_denied", "next": "https://evil.example/"},
        )
        assert err_resp.status_code == 400
    assert not SocialAccount.objects.exists()

    # Redis outage during callback rate limiting returns 503 (never 500 traceback).
    with patch("apps.accounts.oauth_views._auth_budget", side_effect=RedisError("down")):
        outage_resp = c.get(reverse("google_callback"), {"code": "x", "state": "y"})
        assert outage_resp.status_code == 503

    # Verify zero default django-allauth signup / 3rdparty routes are mounted in root URLconf.
    mounted_patterns = [str(p.pattern) for p in get_resolver().url_patterns]
    assert not any("3rdparty" in pat for pat in mounted_patterns)
    assert not any("allauth" in pat for pat in mounted_patterns)


def test_auth025_oauth_connect_rejects_stale_session_auth_hash(settings):
    settings.SOCIALACCOUNT_PROVIDERS = {
        "github": {"APP": {"client_id": "fixture-github", "secret": "fixture-secret"}}
    }
    user = _create_active_user("hashuser", "hashuser@example.test")
    c = Client()
    c.force_login(user)
    with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
        begin = c.post(reverse("oauth-connect", args=["github"]), {"password": PASSWORD})
        assert begin.status_code == 302
        state = parse_qs(urlsplit(begin.url).query)["state"][0]
        # Change password before callback completes -> auth_hash in state is now stale.
        user.set_password("newer-password-888!")
        user.save(update_fields=["password"])
        identity = VerifiedSocialIdentity("github", "gh-stale-1", "hashuser@example.test")
        with (
            patch(
                "apps.accounts.oauth_views.GitHubOAuth2Adapter.get_access_token_data",
                return_value={"access_token": "tok"},
            ),
            patch("apps.accounts.oauth_views.identity_from_callback", return_value=identity),
        ):
            cb = c.get(reverse("github_callback"), {"code": "ok", "state": state})
            assert cb.status_code == 400
    assert not SocialAccount.objects.filter(user=user).exists()


def test_sec009_store001_avatar_and_attachment_reject_oversize_bomb_animated_and_svg():
    group = Group.objects.create(slug="up-g", name="Up")
    node = Node.objects.create(group=group, slug="up-n", name="Up Node")
    user = _create_active_user("uploader", "uploader@example.test")
    topic = Topic.objects.create(node=node, author=user, title="Upload topic", body_md="body")

    c = Client()
    c.force_login(user)
    avatar_url = reverse("upload-avatar")
    attach_url = reverse("upload-topic-attachment", args=[topic.pk])

    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    bad_payloads = [
        ("huge.png", b"\x89PNG\r\n\x1a\n" + b"0" * (5 * 1024 * 1024 + 64), "image/png"),
        ("anim.gif", _make_animated_gif(), "image/gif"),
        ("xss.svg", svg_bytes, "image/svg+xml"),
        ("forged.png", b"<html><script>alert(1)</script></html>", "image/png"),
    ]
    with patch("apps.web.views._auth_budget", return_value=True):
        for filename, data, ctype in bad_payloads:
            for endpoint, field in ((avatar_url, "avatar"), (attach_url, "image")):
                resp = c.post(
                    endpoint,
                    {field: SimpleUploadedFile(filename, data, content_type=ctype)},
                )
                assert resp.status_code == 400, f"{endpoint} accepted bad upload {filename}"

        # >12MP decompression bomb (4000x3500 = 14MP PNG compresses tiny in bytes).
        bomb_buf = io.BytesIO()
        Image.new("1", (4000, 3500), 0).save(bomb_buf, format="PNG")
        bomb_bytes = bomb_buf.getvalue()
        for endpoint, field in ((avatar_url, "avatar"), (attach_url, "image")):
            resp = c.post(
                endpoint,
                {field: SimpleUploadedFile("bomb.png", bomb_bytes, content_type="image/png")},
            )
            assert resp.status_code == 400, f"{endpoint} accepted >12MP bomb"


def test_f03_password_reset_checks_token_before_row_lock_and_rate_limits():
    user = _create_active_user("lockcheck", "lockcheck@example.test")
    with CaptureQueriesContext(connection) as queries:
        ok = reset_password(
            user_id=user.pk,
            token="definitely-invalid-token",
            password="new-password-123!",
            confirmation="new-password-123!",
        )
    assert ok is False
    sqls = [q["sql"].upper() for q in queries.captured_queries]
    assert not any("FOR UPDATE" in s for s in sqls), f"Unexpected row lock on invalid token: {sqls}"

    # reset_account & verify_email enforce rate limit (429 + Retry-After) and Redis 503.
    c = Client()
    with patch("apps.web.views._auth_budget", return_value=False):
        r1 = c.post(
            reverse("reset-password", args=[user.pk]),
            {"token": "bad", "password": "new-password-123!"},
        )
        assert r1.status_code == 429 and "Retry-After" in r1
        r2 = c.post(reverse("verify-email"), {"token": "bad"})
        assert r2.status_code == 429 and "Retry-After" in r2
    with patch("apps.web.views._auth_budget", side_effect=RedisError("down")):
        assert c.post(reverse("verify-email"), {"token": "bad"}).status_code == 503


def test_f04_real_redis_rate_limit_ipv6_64_bucketing_and_multi_dimension(rf):
    """Exercise real Redis pooled connection (in CI / Redis-enabled test env)."""
    req1 = rf.post("/accounts/login/", REMOTE_ADDR="2001:db8:abcd:1234::1")
    req2 = rf.post("/accounts/login/", REMOTE_ADDR="2001:db8:abcd:1234::9999")
    # Both IPv6 addresses fall into the same /64 bucket; limit=2 blocks the 3rd attempt.
    assert auth_budget(req1, "test-ipv6-bucket", limit=2, window_seconds=60) is True
    assert auth_budget(req2, "test-ipv6-bucket", limit=2, window_seconds=60) is True
    assert auth_budget(req2, "test-ipv6-bucket", limit=2, window_seconds=60) is False

    # Multi-dimension: distinct client IPs attacking the same email are still capped.
    req_a = rf.post("/accounts/login/", REMOTE_ADDR="198.51.100.1")
    req_b = rf.post("/accounts/login/", REMOTE_ADDR="198.51.100.2")
    req_c = rf.post("/accounts/login/", REMOTE_ADDR="198.51.100.3")
    victim = "victim@example.test"
    assert auth_budget(req_a, "test-acct-dim", limit=2, window_seconds=60, email=victim) is True
    assert auth_budget(req_b, "test-acct-dim", limit=2, window_seconds=60, email=victim) is True
    assert auth_budget(req_c, "test-acct-dim", limit=2, window_seconds=60, email=victim) is False


def test_f14_f16_f17_session_revocation_and_oauth_only_export_close_guidance():
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "github_signup_enabled": True}
    )
    oauth_user = RegistrationService.register_social(
        identity=VerifiedSocialIdentity("github", "gh-sess-1", "oauthonly@example.test"),
        username="oauthonly",
    )
    # OAuth-only user sees guidance on export & close pages (has_password=False).
    c_oauth = Client()
    c_oauth.force_login(oauth_user)
    exp = c_oauth.get(reverse("export-account"))
    cls = c_oauth.get(reverse("close-account"))
    assert exp.status_code == 200 and exp.context["has_password"] is False
    assert cls.status_code == 200 and cls.context["has_password"] is False

    # Password-backed user can revoke all other active browser sessions from /accounts/security/.
    user = _create_active_user("sessrev", "sessrev@example.test")
    c1, c2 = Client(), Client()
    c1.force_login(user)
    c2.force_login(user)
    assert c2.get(reverse("security-activity")).status_code == 200
    with patch("apps.web.views._auth_budget", return_value=True):
        resp = c1.post(reverse("security-activity"), {"password": PASSWORD})
    assert resp.status_code == 200 and resp.context["revoked"] is True
    assert SecurityEvent.objects.filter(
        user=user, kind=SecurityEvent.Kind.SESSIONS_REVOKED
    ).exists()
    # c2 must now be logged out (redirected to login) while c1 remains authenticated.
    assert c2.get(reverse("security-activity")).status_code == 302
    assert c1.get(reverse("security-activity")).status_code == 200


def test_f07_mail_service_dynamic_site_name_security_notices_and_unknown_outbox_check():
    SiteSettings.objects.update_or_create(pk=1, defaults={"site_name": "TestMoot"})
    group = Group.objects.create(slug="mail-g", name="Mail")
    node = Node.objects.create(group=group, slug="mail-n", name="Mail Node")
    author = _create_active_user("mailauthor", "mailauthor@example.test")
    reporter = _create_active_user("mailrep", "mailrep@example.test")
    mod = User.objects.create_superuser("mailmod", "mailmod@example.test", PASSWORD)
    topic = Topic.objects.create(
        node=node, author=author, title="Hidden notice topic", body_md="hi"
    )
    report = submit_report(
        reporter_id=reporter.pk,
        topic_id=topic.pk,
        reply_id=None,
        category="SPAM",
        reason="Spam test",
    )
    # Drain registration outbox events first so we assert specifically on moderation mail.
    OutboxEvent.objects.all().delete()

    review_report(actor_id=mod.pk, report_id=report.pk, decision="hide", reason="Policy test")
    assert OutboxEvent.objects.filter(event_type="moderation.content_hidden.v1").exists()

    mail.outbox.clear()
    assert process_next_registration("https://forum.example.test") is True
    assert any("TestMoot" in m.subject for m in mail.outbox)

    # Unknown outbox event type is flagged by check_outbox.
    OutboxEvent.objects.create(
        event_type="unknown.orphan.v99",
        aggregate_type="test",
        aggregate_id="1",
        payload={},
    )
    out = io.StringIO()
    with pytest.raises(CommandError, match="Outbox requires attention"):
        call_command("check_outbox", format="prometheus", stdout=out)
    assert "bytemoot_outbox_unknown_pending 1" in out.getvalue()


def test_f22_sql_query_count_regression_ceilings():
    """Guard against N+1 regressions on home, nodes, node detail, topic detail, and search."""
    group = Group.objects.create(slug="sql-g", name="SQL")
    node = Node.objects.create(group=group, slug="sql-n", name="SQL Node")
    author = _create_active_user("sqlauthor", "sqlauthor@example.test")
    topics = [
        Topic(
            node=node,
            author=author,
            title=f"Query ceiling topic {i}",
            body_md="Shared keyword bytemootquery body",
            reply_count=3,
        )
        for i in range(30)
    ]
    Topic.objects.bulk_create(topics)
    topic = Topic.objects.first()
    Reply.objects.bulk_create(
        [
            Reply(topic=topic, author=author, floor_no=i + 1, body_md=f"Reply {i}")
            for i in range(30)
        ]
    )

    c = Client()
    checks = [
        (reverse("home"), 6),
        (reverse("node-directory"), 5),
        (reverse("node-detail", args=[node.slug]), 6),
        (reverse("topic-detail", args=[topic.pk]), 8),
        (reverse("search") + "?q=bytemootquery", 6),
    ]
    for url, limit in checks:
        with CaptureQueriesContext(connection) as ctx:
            resp = c.get(url)
        assert resp.status_code == 200, url
        assert len(ctx.captured_queries) <= limit, (
            f"{url} ran {len(ctx.captured_queries)} queries (limit {limit})"
        )
