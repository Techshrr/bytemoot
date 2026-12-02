from unittest.mock import patch

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from apps.accounts.models import Profile, User
from apps.accounts.services import (
    RegistrationError,
    RegistrationService,
    VerifiedSocialIdentity,
    find_social_login,
)
from apps.discussions.models import Reply, Topic
from apps.discussions.services import publish_reply
from apps.nodes.models import Group, Node
from apps.siteconfig.models import ChangeLog, RegistrationPolicy


@pytest.mark.django_db
def test_account_close_disables_sessions_and_anonymizes_public_author(client):
    user = User(
        username="member", email="member@example.com", created_via=User.Origin.EMAIL,
        status=User.Status.ACTIVE, is_active=True,
    )
    password = "test-only-password!"
    user.set_password(password)
    user.save()
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="general", name="General")
    topic = Topic.objects.create(node=node, author=user, title="Topic", body_md="Body")
    reply = publish_reply(
        author_id=user.pk, node_id=node.pk, topic_id=topic.pk, body_md="Preserved reply",
    )
    topic_url = f"/t/{topic.pk}"
    before = client.get(topic_url)
    assert before.status_code == 200
    assert f'href="/u/{user.pk}">member</a>'.encode() in before.content
    assert "no-store" in before["Cache-Control"]
    another_browser = Client()
    another_browser.force_login(user)
    security_url = "/accounts/security/"
    assert another_browser.get(security_url).status_code == 200
    client.force_login(user)
    url = "/accounts/close/"
    with patch("apps.web.views._auth_budget", return_value=True):
        assert client.post(url, {"password": password}).status_code == 400
        assert client.post(url, {"password": "wrong", "confirm": "yes"}).status_code == 400
        assert client.post(url, {"password": password, "confirm": "yes"}).status_code == 200
    user.refresh_from_db()
    assert user.status == User.Status.CLOSED and user.closed_at
    assert not user.is_active and not user.has_usable_password()
    assert "_auth_user_id" not in client.session
    previous_session = another_browser.get(security_url)
    assert previous_session.status_code == 302
    assert previous_session.url.startswith("/accounts/login/")
    assert not previous_session.wsgi_request.user.is_authenticated
    assert client.get(f"/u/{user.pk}").status_code == 404
    assert client.get("/members/member/").status_code == 404
    page = client.get(topic_url)
    assert page.status_code == 200
    assert "no-store" in page["Cache-Control"]
    assert page.content.decode().count("已注销用户") == 2
    assert b"member" not in page.content
    assert b"Preserved reply" in page.content
    assert Reply.objects.get(pk=reply.pk).author_id == user.pk
    assert ChangeLog.objects.filter(actor=user, subject="account_closed").count() == 1


@pytest.mark.django_db
def test_scrub_closed_profile_preserves_account_id_and_excludes_identifiers_from_audit():
    User.objects.create_superuser("operator", "operator@example.com", "test-password!")
    member = User.objects.create(
        username="member", email="member@example.com", created_via=User.Origin.EMAIL,
        status=User.Status.CLOSED, is_active=False, closed_at=timezone.now(),
    )
    Profile.objects.create(user=member, display_name="Personal name")
    EmailAddress.objects.create(user=member, email=member.email, primary=True, verified=True)
    identity = SocialAccount.objects.create(
        user=member, provider="github", uid="123456", extra_data={"email": member.email},
    )
    SocialToken.objects.create(account=identity, token="fixture-token")
    options = {"actor": "operator", "reason": "Reviewed request A123"}
    call_command("scrub_closed_profile", member.pk, **options)
    assert Profile.objects.filter(user=member).exists()
    call_command("scrub_closed_profile", member.pk, apply=True, **options)
    call_command("scrub_closed_profile", member.pk, apply=True, **options)
    member.refresh_from_db()
    assert member.username.startswith("closed_")
    assert member.email.endswith("@account.invalid")
    assert not Profile.objects.filter(user=member).exists()
    assert not EmailAddress.objects.filter(user=member).exists()
    identity.refresh_from_db()
    assert identity.uid == "123456" and identity.user_id == member.pk
    assert identity.extra_data == {}
    assert not SocialToken.objects.filter(account=identity).exists()
    log = ChangeLog.objects.get(subject="closed_profile_scrubbed")
    assert log.old_values == {}
    assert log.new_values == {"user_id": member.pk}
    alias = member.username
    SocialAccount.objects.filter(pk=identity.pk).update(extra_data={"legacy": True})
    call_command("scrub_closed_profile", member.pk, apply=True, **options)
    identity.refresh_from_db()
    member.refresh_from_db()
    assert identity.extra_data == {}
    assert member.username == alias

    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "github_signup_enabled": True},
    )
    verified = VerifiedSocialIdentity("github", identity.uid, "new-address@example.test")
    with pytest.raises(RegistrationError, match="ACCOUNT_UNAVAILABLE"):
        find_social_login(verified)
    with pytest.raises(RegistrationError, match="IDENTITY_CONFLICT"):
        RegistrationService.register_social(identity=verified, username="newmember")
    assert not User.objects.filter(username="newmember").exists()
    assert SocialAccount.objects.get(provider="github", uid=identity.uid).user_id == member.pk
