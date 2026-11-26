from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import RegistrationError, RegistrationService
from apps.accounts.verification import (
    EmailVerificationError,
    confirm_email_verification,
    issue_email_verification,
    queue_verification_resend,
)
from apps.invitations.models import Invitation, Redemption
from apps.invitations.services import issue
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog, RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "local-test-correct-horse-731!"


@pytest.fixture(autouse=True)
def invitation_keys(settings):
    settings.INVITATION_CURRENT_KEY_VERSION = 1
    settings.INVITATION_CODE_KEYS = {1: "a" * 64}
    settings.INVITATION_EMAIL_KEYS = {1: "b" * 64}


def test_expired_pending_cleanup_preserves_consumed_invitation_and_blocks_replay():
    operator = User.objects.create_superuser("operator", "operator@example.com", PASSWORD)
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "INVITE_ONLY", "email_signup_enabled": True},
    )
    code = issue(actor=operator, max_uses=1, note="AUTH-030 fixture")
    stale = RegistrationService.register_email(
        username="staleuser", email="stale@example.com", password=PASSWORD, invite_code=code,
    )
    _, stale_token = issue_email_verification(stale.pk)

    fresh_code = issue(actor=operator, max_uses=1, note="Fresh pending fixture")
    fresh = RegistrationService.register_email(
        username="freshuser", email="fresh@example.com", password=PASSWORD, invite_code=fresh_code,
    )

    User.objects.filter(pk=stale.pk).update(date_joined=timezone.now() - timedelta(hours=96))

    with pytest.raises(CommandError, match="at least 24"):
        call_command(
            "purge_expired_pending_accounts",
            actor="operator", reason="Too short", older_than_hours=12,
        )
    with pytest.raises(CommandError, match="superuser"):
        call_command(
            "purge_expired_pending_accounts",
            actor="freshuser", reason="Not allowed", apply=True,
        )

    preview = StringIO()
    call_command(
        "purge_expired_pending_accounts",
        actor="operator", reason="AUTH-030 preview", stdout=preview,
    )
    assert "Eligible expired pending accounts: 1." in preview.getvalue()
    stale.refresh_from_db()
    assert stale.status == User.Status.PENDING_VERIFICATION

    applied = StringIO()
    call_command(
        "purge_expired_pending_accounts",
        actor="operator", reason="AUTH-030 scheduled cleanup", apply=True, stdout=applied,
    )
    assert "Closed expired pending accounts: 1." in applied.getvalue()

    stale.refresh_from_db()
    fresh.refresh_from_db()
    assert stale.status == User.Status.CLOSED
    assert not stale.is_active and stale.closed_at is not None
    assert not stale.has_usable_password()
    assert fresh.status == User.Status.PENDING_VERIFICATION

    # Consumed invitation and redemption stay immutable: no ghost invite refund or replay.
    redemption = Redemption.objects.get(user=stale)
    invitation = Invitation.objects.get(pk=redemption.invitation_id)
    assert invitation.uses == 1
    with pytest.raises(RegistrationError) as caught:
        RegistrationService.register_email(
            username="another", email="another@example.com", password=PASSWORD, invite_code=code,
        )
    assert caught.value.code == "INVITE_EXHAUSTED"

    # Old verification token and resend are rejected after expiry closure.
    with pytest.raises(EmailVerificationError):
        confirm_email_verification(stale_token)
    outbox_before = OutboxEvent.objects.count()
    queue_verification_resend("stale@example.com")
    assert OutboxEvent.objects.count() == outbox_before

    # Audit log contains IDs/counts only, never raw email addresses.
    log = ChangeLog.objects.get(subject="pending_accounts_expired")
    assert log.actor_id == operator.pk
    assert log.new_values["user_ids"] == [stale.pk]
    assert "stale@example.com" not in str(log.new_values)
