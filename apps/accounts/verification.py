"""Internal confirmation of the primary email for newly registered accounts."""

from allauth.account.models import EmailAddress
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from apps.notifications.models import OutboxEvent

from .models import SecurityEvent, User
from .security_events import record_security_event

TOKEN_SALT = "bytemoot.accounts.initial-email-verification.v1"
TOKEN_MAX_AGE = 24 * 60 * 60


class EmailVerificationError(Exception):
    """Invalid, expired or already consumed initial confirmation."""


@sensitive_variables()
@transaction.atomic
def queue_verification_resend(email):
    try:
        email = User.objects.normalize_email(email)
        user = User.objects.select_for_update().filter(email=email).first()
        _pending_address(user)
    except (ValidationError, EmailVerificationError):
        return
    window = int(timezone.now().timestamp()) // 300
    OutboxEvent.objects.get_or_create(
        idempotency_key=f"verification-resend:{user.pk}:{window}",
        defaults={
            "event_type": "account.verification_requested.v1",
            "aggregate_type": "user",
            "aggregate_id": user.pk,
        },
    )


def _pending_address(user, *, lock=False):
    if user is None or user.status != User.Status.PENDING_VERIFICATION:
        raise EmailVerificationError()
    addresses = EmailAddress.objects.select_for_update() if lock else EmailAddress.objects
    address = addresses.filter(user=user, primary=True, verified=False, email=user.email).first()
    if address is None or address.email != user.email:
        raise EmailVerificationError()
    return address


def _binding(address):
    return salted_hmac(TOKEN_SALT + ".address", address.email, algorithm="sha256").hexdigest()


@sensitive_variables()
def issue_email_verification(user_id):
    """Return the recipient and a short-lived token for an internal mail sender."""
    address = _pending_address(User.objects.filter(pk=user_id).first())
    token = signing.dumps([user_id, address.pk, _binding(address)], salt=TOKEN_SALT)
    return address.email, token


@sensitive_variables()
@transaction.atomic
def confirm_email_verification(token):
    if not isinstance(token, str) or len(token) > 512:
        raise EmailVerificationError()
    try:
        user_id, address_id, binding = signing.loads(
            token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE,
        )
    except signing.BadSignature:
        raise EmailVerificationError() from None

    user = User.objects.select_for_update().filter(pk=user_id).first()
    address = _pending_address(user, lock=True)
    if address.pk != address_id or not constant_time_compare(binding, _binding(address)):
        raise EmailVerificationError()
    if not address.can_set_verified():
        raise EmailVerificationError()
    address.verified = True
    address.save(update_fields=["verified"])
    user.status = User.Status.ACTIVE
    user.is_active = True
    user.save(update_fields=["status", "is_active", "updated_at"])
    record_security_event(user.pk, SecurityEvent.Kind.EMAIL_VERIFIED)
    return user
