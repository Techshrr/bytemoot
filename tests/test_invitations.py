from datetime import timedelta

import pytest
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.invitations.models import Invitation, Redemption
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog


@pytest.fixture(autouse=True)
def invitation_keys(settings):
    settings.INVITATION_CURRENT_KEY_VERSION = 1
    settings.INVITATION_CODE_KEYS = {1: "test-code-key-" * 4}
    settings.INVITATION_EMAIL_KEYS = {1: "test-email-key-" * 4}


@pytest.fixture
def actor(db):
    return User.objects.create_superuser("operator", "operator@example.com", "test-secret")


@pytest.mark.django_db
def test_issue_only_stores_digests_and_precheck_does_not_consume(actor):
    from apps.invitations.services import issue, precheck

    raw = issue(actor=actor, bound_email=" Person@EXAMPLE.com ")
    invitation = precheck(raw, "person@example.com")
    assert invitation.uses == 0
    assert len(invitation.code_digest) == len(invitation.bound_email_digest) == 64
    assert raw not in str(list(Invitation.objects.values()))
    audit = str(list(ChangeLog.objects.values())) + str(list(OutboxEvent.objects.values()))
    assert raw not in audit
    assert "person@example.com" not in audit.lower()
    assert invitation.code_digest not in audit
    assert not Redemption.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "condition,code",
    [
        ("expired", "INVITE_EXPIRED"),
        ("revoked", "INVITE_REVOKED"),
        ("exhausted", "INVITE_EXHAUSTED"),
        ("binding", "INVITE_EMAIL_MISMATCH"),
    ],
)
def test_precheck_rejects_unusable_codes(actor, condition, code):
    from apps.invitations.errors import InvitationError
    from apps.invitations.services import issue, precheck, revoke

    raw = issue(actor=actor, bound_email="person@example.com" if condition == "binding" else None)
    if condition == "expired":
        Invitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    elif condition == "revoked":
        revoke(actor=actor, invitation_id=Invitation.objects.get().pk)
    elif condition == "exhausted":
        Invitation.objects.update(uses=1)
    with pytest.raises(InvitationError) as error:
        precheck(raw, "other@example.com")
    assert error.value.code == code


@pytest.mark.django_db
@pytest.mark.parametrize(
    "raw", ["", "1.short", "01." + "a" * 43, "1." + "a" * 10000, None, "unknown"]
)
def test_malformed_codes_are_rejected(raw):
    from apps.invitations.errors import InvitationError
    from apps.invitations.services import precheck

    with pytest.raises(InvitationError) as error:
        precheck(raw, "person@example.com")
    assert error.value.code == "INVITE_INVALID"


@pytest.mark.django_db
def test_key_rotation_keeps_old_codes_valid(actor, settings):
    from apps.invitations.services import issue, precheck

    raw = issue(actor=actor, bound_email="person@example.com")
    settings.INVITATION_CODE_KEYS = {1: "test-code-key-" * 4, 2: "second-code-key-" * 4}
    settings.INVITATION_EMAIL_KEYS = {1: "test-email-key-" * 4, 2: "second-email-key-" * 4}
    settings.INVITATION_CURRENT_KEY_VERSION = 2
    newer = issue(actor=actor)
    assert newer.startswith("2.")
    assert precheck(raw, "PERSON@example.com").code_key_version == 1


@pytest.mark.django_db
@pytest.mark.parametrize("keys", [{}, {1: "short"}, {1: "test-email-key-" * 4}])
def test_missing_short_or_shared_keys_fail_closed(actor, settings, keys):
    from apps.invitations.services import issue

    settings.INVITATION_CODE_KEYS = keys
    with pytest.raises(ImproperlyConfigured):
        issue(actor=actor)
    assert not Invitation.objects.exists()


@pytest.mark.django_db
def test_admin_permission_is_refreshed(actor):
    from apps.invitations.services import issue, revoke

    raw = issue(actor=actor)
    User.objects.filter(pk=actor.pk).update(is_superuser=False)
    with pytest.raises(PermissionDenied):
        issue(actor=actor)
    with pytest.raises(PermissionDenied):
        revoke(actor=actor, invitation_id=Invitation.objects.get().pk)
    assert raw
    assert Invitation.objects.get().state == "ACTIVE"


@pytest.mark.django_db
def test_issue_and_revoke_roll_back_when_audit_fails(actor, monkeypatch):
    from apps.invitations.services import issue, revoke

    raw = issue(actor=actor)

    def fail(**kwargs):
        raise RuntimeError("injected audit failure")

    monkeypatch.setattr(ChangeLog.objects, "create", fail)
    with pytest.raises(RuntimeError):
        issue(actor=actor)
    with pytest.raises(RuntimeError):
        revoke(actor=actor, invitation_id=Invitation.objects.get().pk)
    assert Invitation.objects.count() == 1
    assert Invitation.objects.get().state == "ACTIVE"
    assert not OutboxEvent.objects.exists()
    assert raw


@pytest.mark.django_db(transaction=True)
def test_lock_and_redemption_require_transaction(actor):
    from django.db.transaction import TransactionManagementError

    from apps.invitations.services import issue, lock_valid, precheck, redeem_locked

    raw = issue(actor=actor)
    invitation = precheck(raw, actor.email)
    with pytest.raises(TransactionManagementError):
        lock_valid(raw, actor.email)
    with pytest.raises(TransactionManagementError):
        redeem_locked(invitation, actor, "EMAIL")
    with transaction.atomic():
        locked = lock_valid(raw, actor.email)
        redeem_locked(locked, actor, "EMAIL")
    assert Invitation.objects.get().uses == 1
    assert Redemption.objects.count() == 1


@pytest.mark.django_db
def test_redemption_rechecks_stale_invite_and_rolls_back(actor):
    from apps.invitations.errors import InvitationError
    from apps.invitations.services import issue, precheck, redeem_locked, revoke

    raw = issue(actor=actor)
    stale = precheck(raw, actor.email)
    revoke(actor=actor, invitation_id=stale.pk)
    with transaction.atomic(), pytest.raises(InvitationError) as error:
        redeem_locked(stale, actor, "EMAIL")
    assert error.value.code == "INVITE_REVOKED"
    assert not Redemption.objects.exists()
    assert Invitation.objects.get().uses == 0


@pytest.mark.django_db
def test_redemption_and_counter_roll_back_together(actor):
    from apps.invitations.services import issue, lock_valid, redeem_locked

    raw = issue(actor=actor)
    with pytest.raises(RuntimeError), transaction.atomic():
        invitation = lock_valid(raw, actor.email)
        redeem_locked(invitation, actor, "EMAIL")
        raise RuntimeError("injected later transaction failure")
    assert not Redemption.objects.exists()
    assert Invitation.objects.get().uses == 0


@pytest.mark.django_db
def test_revoke_is_idempotent(actor):
    from apps.invitations.services import issue, revoke

    issue(actor=actor)
    invitation_id = Invitation.objects.get().pk
    revoke(actor=actor, invitation_id=invitation_id)
    revoke(actor=actor, invitation_id=invitation_id)
    assert ChangeLog.objects.count() == 2
    assert not OutboxEvent.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "options",
    [
        {"max_uses": True},
        {"max_uses": 0},
        {"max_uses": 2147483648},
        {"note": "x" * 161},
        {"expires_at": "tomorrow"},
        {"bound_email": ""},
    ],
)
def test_issue_invalid_options_write_nothing(actor, options):
    from django.core.exceptions import ValidationError

    from apps.invitations.errors import InvitationError
    from apps.invitations.services import issue

    with pytest.raises((ValidationError, InvitationError)):
        issue(actor=actor, **options)
    assert not Invitation.objects.exists()
    assert not ChangeLog.objects.exists()
    assert not OutboxEvent.objects.exists()

@pytest.mark.django_db
def test_unknown_version_is_invalid_invitation():
    from apps.invitations.errors import InvitationError
    from apps.invitations.services import precheck

    with pytest.raises(InvitationError) as error:
        precheck('2.' + 'a' * 43, 'person@example.com')
    assert error.value.code == 'INVITE_INVALID'
