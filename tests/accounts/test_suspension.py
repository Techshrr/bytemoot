import pytest
from allauth.socialaccount.models import SocialAccount
from django.core.management import call_command
from django.test import Client

from apps.accounts.models import User
from apps.accounts.services import RegistrationError, VerifiedSocialIdentity, find_social_login
from apps.siteconfig.models import ChangeLog


@pytest.mark.django_db
def test_restore_does_not_revive_sessions_created_before_suspension(client):
    actor = User.objects.create_superuser("operator", "operator@example.test", "operator-fixture!")
    member = User(
        username="member", email="member@example.test", created_via=User.Origin.EMAIL,
        status=User.Status.ACTIVE, is_active=True,
    )
    password = "member-fixture-password!"
    member.set_password(password)
    member.save()
    SocialAccount.objects.create(user=member, provider="github", uid="fixture-subject")
    identity = VerifiedSocialIdentity("github", "fixture-subject", member.email)
    assert find_social_login(identity) == member
    client.force_login(member)
    assert client.get("/accounts/notifications/").status_code == 200
    options = {"actor": actor.username, "reason": "Reviewed account restriction"}

    call_command("set_account_suspension", member.username, "suspend", **options)
    call_command("set_account_suspension", member.username, "suspend", **options)
    with pytest.raises(RegistrationError, match="ACCOUNT_UNAVAILABLE"):
        find_social_login(identity)
    assert not Client().login(username=member.username, password=password)

    call_command("set_account_suspension", member.username, "restore", **options)
    response = client.get("/accounts/notifications/")
    assert response.status_code == 302 and response.url == "/accounts/login/"
    assert find_social_login(identity) == member
    assert client.login(username=member.username, password=password)
    assert client.get("/accounts/notifications/").status_code == 200
    assert list(
        ChangeLog.objects.filter(actor=actor, subject="account_suspension").order_by("pk")
        .values_list("new_values__status", flat=True)
    ) == ["SUSPENDED", "ACTIVE"]
