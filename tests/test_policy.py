from unittest.mock import patch
from xml.etree import ElementTree

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.accounts.models import User
from apps.discussions.models import Topic
from apps.invitations.models import Invitation
from apps.nodes.models import Group, Node
from apps.siteconfig.models import ChangeLog, RegistrationPolicy
from apps.web.seo import TopicSitemap


@pytest.mark.django_db
def test_sitemap_and_canonical_follow_public_visibility(client, settings, monkeypatch):
    actor = User.objects.create_superuser("operator", "operator@example.test", "test-secret")
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="open", name="Open")
    hidden = Node.objects.create(group=group, slug="hidden", name="Hidden", status="HIDDEN")
    first = Topic.objects.create(node=node, author=actor, title="Public", body_md='A & "B"')
    second = Topic.objects.create(node=node, author=actor, title="Second", body_md="Text")
    Topic.objects.create(node=hidden, author=actor, title="Private", body_md="Text")
    assert client.get("/sitemap.xml").status_code == 404
    settings.ALLOW_ROBOTS_INDEXING = True
    call_command("set_robots_indexing", "allow", actor=actor.username, reason="Index test")
    monkeypatch.setattr(TopicSitemap, "limit", 1)

    def locations(path):
        response = client.get(path)
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        return [element.text for element in ElementTree.fromstring(response.content)
                .findall(".//{*}loc")]

    origin = "http://testserver"
    assert origin + "/sitemap-topics.xml?p=2" in locations("/sitemap.xml")
    assert locations("/sitemap-nodes.xml") == [origin + "/go/open"]
    assert locations("/sitemap-topics.xml") == [f"{origin}/t/{first.pk}"]
    assert locations("/sitemap-topics.xml?p=2") == [f"{origin}/t/{second.pk}"]
    assert (origin + "/sitemap.xml").encode() in client.get("/robots.txt").content
    public_response = client.get(f"/t/{first.pk}?utm_source=test")
    assert "X-Robots-Tag" not in public_response
    page = public_response.content.decode()
    assert f'<link rel="canonical" href="{origin}/t/{first.pk}">' in page
    assert 'content="A &amp; &quot;B&quot;"' in page
    assert f'<link rel="canonical" href="{origin}/">' in client.get("/").content.decode()
    assert f'<link rel="canonical" href="{origin}/nodes">' in client.get("/nodes").content.decode()
    assert (
        f'<link rel="canonical" href="{origin}/go/open">'
        in client.get("/go/open").content.decode()
    )
    # Permission-checked 301 compatibility redirects for legacy URLs.
    legacy_node = client.get("/nodes/open/")
    assert legacy_node.status_code == 301 and legacy_node.url == "/go/open"
    assert client.get("/nodes/hidden/").status_code == 404
    legacy_topic = client.get(f"/topics/{first.pk}/")
    assert legacy_topic.status_code == 301 and legacy_topic.url == f"/t/{first.pk}"
    legacy_member = client.get(f"/members/{actor.username}/")
    assert legacy_member.status_code == 301 and legacy_member.url == f"/u/{actor.pk}"
    first.status = Topic.Status.HIDDEN
    first.save(update_fields=["status"])
    assert client.get(f"/topics/{first.pk}/").status_code == 404
    assert locations("/sitemap-topics.xml") == [f"{origin}/t/{second.pk}"]
    assert client.get("/sitemap-topics.xml?p=2").status_code == 404
    second.status = Topic.Status.DELETED
    second.save(update_fields=["status"])
    for topic in (first, second):
        response = client.get(f"/t/{topic.pk}")
        assert response.status_code == 404
        assert response["X-Robots-Tag"] == "noindex, nofollow"
        assert b'rel="canonical"' not in response.content
    assert locations("/sitemap-topics.xml") == []
    assert "noindex" in client.get("/accounts/security/")["X-Robots-Tag"]
    settings.ALLOW_ROBOTS_INDEXING = False
    assert client.get("/sitemap-topics.xml").status_code == 404


@pytest.mark.django_db
def test_site_brand_command_updates_public_home_and_audits_once(client):
    actor = User.objects.create_superuser("operator", "operator@example.com", "test-secret")
    for _ in range(2):
        call_command(
            "configure_site_brand", actor=actor.username, name="ByteMoot Labs",
            description='Tech & "builders"', reason="Brand update",
        )
    page = client.get("/").content.decode()
    assert "<title>ByteMoot Labs</title>" in page
    assert 'content="Tech &amp; &quot;builders&quot;"' in page
    assert ChangeLog.objects.filter(actor=actor, subject="site_settings").count() == 1


@pytest.mark.django_db
def test_indexing_requires_deployment_and_database_flags(client, settings):
    actor = User.objects.create_superuser("operator", "operator@example.com", "test-secret")
    options = {"actor": actor.username, "reason": "Reviewed search policy"}
    assert b"Allow:" not in client.get("/robots.txt").content
    assert "noindex" in client.get("/")["X-Robots-Tag"]
    with pytest.raises(CommandError):
        call_command("set_robots_indexing", "allow", **options)
    settings.ALLOW_ROBOTS_INDEXING = True
    assert "noindex" in client.get("/")["X-Robots-Tag"]
    call_command("set_robots_indexing", "allow", **options)
    robots_body = client.get("/robots.txt").content
    assert b"Allow: /t/" in robots_body and b"Allow: /go/" in robots_body
    assert b"Allow: /u/" in robots_body and b"Allow: /nodes$" in robots_body
    assert "X-Robots-Tag" not in client.get("/")
    assert "noindex" in client.get("/accounts/login/")["X-Robots-Tag"]
    settings.ALLOW_ROBOTS_INDEXING = False
    assert "noindex" in client.get("/")["X-Robots-Tag"]


@pytest.mark.django_db
def test_maintenance_preserves_health_probes_and_registration_policy(client, settings):
    settings.CHECK_SITE_MAINTENANCE = True
    actor = User.objects.create_superuser("operator", "operator@example.com", "test-secret")
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "OPEN"})
    options = {"actor": actor.username, "reason": "Maintenance test"}
    call_command("set_maintenance", "on", **options)
    response = client.get("/")
    assert response.status_code == 503
    assert response["Retry-After"] == "300"
    assert "no-store" in response["Cache-Control"]
    assert "noindex" in response["X-Robots-Tag"]
    assert client.post("/accounts/signup/", {}).status_code == 503
    assert client.get("/healthz").status_code == 200
    with patch("apps.web.views.Redis.from_url") as redis:
        assert client.get("/readyz").status_code == 200
        redis.assert_called_once()
    assert RegistrationPolicy.objects.get(pk=1).mode == "OPEN"
    call_command("set_maintenance", "off", **options)
    assert client.get("/").status_code == 200
    assert ChangeLog.objects.filter(actor=actor, subject="site_settings").count() == 2


@pytest.mark.django_db
def test_manage_registration_reauthenticates_and_rejects_stale_updates(client, settings):
    actor = User.objects.create_superuser("operator", "operator@example.com", "test-secret")
    policy, _ = RegistrationPolicy.objects.get_or_create(pk=1)
    url = "/manage/registration/"
    assert client.get(url).status_code == 403
    client.force_login(actor)
    data = {
        "mode": "INVITE_ONLY", "email_signup_enabled": True, "reason": "Review complete",
        "version": policy.version, "password": "test-secret",
    }
    with patch("apps.web.views._auth_budget", return_value=True):
        assert client.post(url, {**data, "password": "wrong"}).status_code == 400
        assert client.post(url, {**data, "github_signup_enabled": True}).status_code == 400
        assert not ChangeLog.objects.exists()
        settings.SOCIALACCOUNT_PROVIDERS = {
            "github": {"APP": {"client_id": "test-client", "secret": "test-secret"}},
        }
        assert client.post(url, {**data, "github_signup_enabled": True}).status_code == 302
        assert client.post(url, {**data, "mode": "OPEN"}).status_code == 409
    policy.refresh_from_db()
    assert policy.mode == "INVITE_ONLY"
    assert policy.github_signup_enabled and not policy.google_signup_enabled
    assert ChangeLog.objects.filter(actor=actor, subject="registration_policy").count() == 1


@pytest.mark.django_db
def test_invitation_management_reveals_code_only_at_issue_and_revokes(client, settings):
    settings.INVITATION_CODE_KEYS = {1: "a" * 64}
    settings.INVITATION_EMAIL_KEYS = {1: "b" * 64}
    actor = User.objects.create_superuser("operator", "operator@example.com", "test-secret")
    url = "/manage/invitations/"
    assert client.get(url).status_code == 403
    client.force_login(actor)
    data = {"action": "issue", "max_uses": 2, "password": "test-secret"}
    with patch("apps.web.views._auth_budget", return_value=True):
        assert client.post(url, {**data, "password": "wrong"}).status_code == 400
        assert not Invitation.objects.exists()
        response = client.post(url, data)
        assert response.status_code == 201
        assert "no-store" in response["Cache-Control"]
        token = response.context["issued"]
        invitation = Invitation.objects.get()
        assert token and token != invitation.code_digest
        assert token.encode() not in client.get(url).content
        assert client.post(url, {
            "action": "revoke", "invitation_id": invitation.pk, "password": "test-secret",
        }).status_code == 302
    invitation.refresh_from_db()
    assert invitation.state == Invitation.State.REVOKED


@pytest.mark.django_db
def test_policy_update_is_audited_and_versioned():
    from apps.siteconfig.services import update_registration_policy

    actor = User.objects.create_superuser('operator', 'operator@example.com', 'test-secret')
    policy, _ = RegistrationPolicy.objects.get_or_create(pk=1)
    version = policy.version
    result = update_registration_policy(actor=actor, mode='INVITE_ONLY', reason='Local test')
    assert result.mode == 'INVITE_ONLY'
    assert result.version == version + 1
    audit = ChangeLog.objects.get(subject='registration_policy')
    assert audit.old_values['mode'] == 'CLOSED'
    assert audit.new_values['mode'] == 'INVITE_ONLY'
    assert audit.actor_id == actor.pk


@pytest.mark.django_db
def test_policy_update_denies_inactive_admin():
    from apps.siteconfig.services import update_registration_policy

    actor = User.objects.create_superuser('operator', 'operator@example.com', 'test-secret')
    User.objects.filter(pk=actor.pk).update(is_active=False, status='SUSPENDED')
    with pytest.raises(PermissionDenied):
        update_registration_policy(actor=actor, mode='OPEN', reason='Local test')
    assert not ChangeLog.objects.exists()


@pytest.mark.django_db
def test_policy_update_rolls_back_when_audit_fails(monkeypatch):
    from apps.siteconfig.services import update_registration_policy

    actor = User.objects.create_superuser('operator', 'operator@example.com', 'test-secret')
    RegistrationPolicy.objects.get_or_create(pk=1)

    def fail(**kwargs):
        raise RuntimeError('injected failure')

    monkeypatch.setattr(ChangeLog.objects, 'create', fail)
    with pytest.raises(RuntimeError):
        update_registration_policy(actor=actor, mode='OPEN', reason='Local test')
    assert RegistrationPolicy.objects.get(pk=1).mode == 'CLOSED'
