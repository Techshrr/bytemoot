import json
from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from apps.accounts.adapters import ClosedAccountAdapter
from apps.accounts.models import User
from apps.invitations.models import Invitation, Redemption
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "local-test-correct-horse-731!"


@pytest.fixture(autouse=True)
def invitation_keys(settings):
    settings.INVITATION_CURRENT_KEY_VERSION = 1
    settings.INVITATION_CODE_KEYS = {1: "a" * 64}
    settings.INVITATION_EMAIL_KEYS = {1: "b" * 64}


@pytest.fixture
def policy():
    policy, _ = RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})
    return policy


@pytest.fixture
def actor():
    return User.objects.create_superuser("operator", "operator@example.com", PASSWORD)


def register(**kwargs):
    from apps.accounts.services import RegistrationService

    return RegistrationService.register_email(
        **{
            "username": "member",
            "email": "member@example.com",
            "password": PASSWORD,
            **kwargs,
        }
    )


def assert_registration_error(code, **kwargs):
    from apps.accounts.services import RegistrationError

    with pytest.raises(RegistrationError) as caught:
        register(**kwargs)
    assert caught.value.code == code


def test_closed_and_missing_policy_fail_closed(policy):
    assert_registration_error("REGISTRATION_CLOSED")
    policy.delete()
    assert_registration_error("REGISTRATION_CLOSED")
    assert not User.objects.exists()
    assert not EmailAddress.objects.exists()
    assert not OutboxEvent.objects.exists()


def test_open_registration_creates_pending_identity_and_event(policy):
    policy.mode = "OPEN"
    policy.save()
    user = register(username=" MEMBER ", email=" Member@EXAMPLE.com ")
    assert user.username == "member"
    assert user.email == "member@example.com"
    assert user.status == "PENDING_VERIFICATION"
    assert not user.is_active and not user.is_staff and not user.is_superuser
    assert user.created_via == "EMAIL"
    assert user.password != PASSWORD and user.check_password(PASSWORD)
    address = EmailAddress.objects.get(user=user)
    assert address.email == user.email and address.primary and not address.verified
    event = OutboxEvent.objects.get(event_type="account.registered.v1")
    assert event.aggregate_id == user.pk
    assert event.payload == {"user_id": user.pk, "channel": "EMAIL"}
    assert event.status == "PENDING"
    assert not Redemption.objects.exists()


@pytest.mark.parametrize("mode", ["OPEN", "INVITE_ONLY"])
def test_email_channel_disabled_blocks_creation(policy, mode):
    policy.mode = mode
    policy.email_signup_enabled = False
    policy.save()
    assert_registration_error("CHANNEL_DISABLED")
    assert not User.objects.exists()


def test_invite_only_requires_invite(policy):
    policy.mode = "INVITE_ONLY"
    policy.save()
    assert_registration_error("INVITE_REQUIRED")
    assert not User.objects.exists()


def test_registration_atomically_redeems_invite(policy, actor):
    from apps.invitations.services import issue, precheck

    policy.mode = "INVITE_ONLY"
    policy.save()
    code = issue(actor=actor, bound_email=" Member@EXAMPLE.com ")
    precheck(code, "member@example.com")
    assert Invitation.objects.get().uses == 0
    user = register(invite_code=code)
    assert Invitation.objects.get().uses == 1
    redemption = Redemption.objects.get(user=user)
    assert redemption.channel == "EMAIL"
    assert redemption.invitation_id == Invitation.objects.get().pk
    assert EmailAddress.objects.filter(user=user).count() == 1
    assert OutboxEvent.objects.filter(event_type="account.registered.v1").count() == 1
    serialized = json.dumps(list(OutboxEvent.objects.values("payload")))
    assert code not in serialized and user.email not in serialized and PASSWORD not in serialized
    assert_registration_error(
        "INVITE_EXHAUSTED", username="another", email="member@example.com", invite_code=code
    )
    assert User.objects.filter(created_via="EMAIL").count() == 1


@pytest.mark.parametrize(
    "case,code",
    [
        ("invalid", "INVITE_INVALID"),
        ("expired", "INVITE_EXPIRED"),
        ("revoked", "INVITE_REVOKED"),
        ("bound", "INVITE_EMAIL_MISMATCH"),
    ],
)
def test_invite_rejections_leave_no_account(policy, actor, case, code):
    from apps.invitations.services import issue

    policy.mode = "INVITE_ONLY"
    policy.save()
    raw = issue(actor=actor, bound_email="elsewhere@example.com" if case == "bound" else None)
    if case == "invalid":
        raw = "not-a-token"
    elif case == "expired":
        Invitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    elif case == "revoked":
        Invitation.objects.update(state="REVOKED")
    assert_registration_error(code, invite_code=raw)
    assert not User.objects.filter(created_via="EMAIL").exists()
    assert not EmailAddress.objects.exists()
    assert not Redemption.objects.exists()
    assert Invitation.objects.get().uses == 0
    assert not OutboxEvent.objects.filter(event_type="account.registered.v1").exists()


@pytest.mark.parametrize("case", ["valid", "expired", "invalid"])
def test_open_ignores_optional_invites_without_consuming(policy, actor, case):
    from apps.invitations.services import issue

    policy.mode = "OPEN"
    policy.save()
    raw = issue(actor=actor)
    if case == "expired":
        Invitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    if case == "invalid":
        raw = "invalid"
    register(invite_code=raw)
    assert Invitation.objects.get().uses == 0
    assert not Redemption.objects.exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("username", " MEMBER "),
        ("email", " Member@EXAMPLE.com "),
    ],
)
def test_normalized_identity_conflict_does_not_consume_invite(policy, actor, field, value):
    from apps.invitations.services import issue

    policy.mode = "OPEN"
    policy.save()
    original = register()
    policy.mode = "INVITE_ONLY"
    policy.save()
    raw = issue(actor=actor)
    kwargs = {"username": "second", "email": "second@example.com", field: value}
    assert_registration_error("IDENTITY_CONFLICT", invite_code=raw, **kwargs)
    assert Invitation.objects.get().uses == 0
    assert not Redemption.objects.exists()
    assert EmailAddress.objects.count() == 1
    assert OutboxEvent.objects.filter(event_type="account.registered.v1").count() == 1
    original.refresh_from_db()
    assert original.email == "member@example.com"


def test_outbox_failure_rolls_back_every_registration_write(policy, actor, monkeypatch):
    from apps.invitations.services import issue

    policy.mode = "INVITE_ONLY"
    policy.save()
    raw = issue(actor=actor)
    count = OutboxEvent.objects.count()

    def fail(**kwargs):
        raise RuntimeError("injected outbox failure")

    monkeypatch.setattr(OutboxEvent.objects, "create", fail)
    with pytest.raises(RuntimeError, match="injected outbox failure"):
        register(invite_code=raw)
    assert User.objects.count() == 1
    assert not EmailAddress.objects.exists()
    assert not Redemption.objects.exists()
    assert Invitation.objects.get().uses == 0
    assert OutboxEvent.objects.count() == count


@pytest.mark.parametrize(
    "changes",
    [
        {"username": "ab"},
        {"username": "a" * 25},
        {"email": "invalid"},
        {"password": ""},
        {"password": "password"},
        {"username": None},
        {"email": None},
        {"password": None},
    ],
)
def test_invalid_input_does_not_create_records(policy, changes):
    policy.mode = "OPEN"
    policy.save()
    assert_registration_error("INVALID_INPUT", **changes)
    assert not User.objects.exists()
    assert not EmailAddress.objects.exists()
    assert not OutboxEvent.objects.exists()


def test_unimplemented_social_and_allauth_creation_are_denied(policy):
    from apps.accounts.services import RegistrationError, RegistrationService

    policy.mode = "OPEN"
    policy.save()
    with pytest.raises(RegistrationError) as caught:
        RegistrationService.register_social(identity=None, username="member")
    assert caught.value.code == "INVALID_IDENTITY"
    adapter = ClosedAccountAdapter()
    assert adapter.is_open_for_signup(None) is False
    with pytest.raises(PermissionDenied):
        adapter.save_user(None, User(), None)
    with pytest.raises(PermissionDenied):
        User.objects.create_user("member", "member@example.com", PASSWORD)
    assert not User.objects.exists()
