"""Internal invitation operations; public routes require reauthentication and rate limits."""

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.accounts.models import User
from apps.siteconfig.models import ChangeLog

from .errors import InvitationError
from .models import Invitation, Redemption


@sensitive_variables()
def _keys(version):
    code = settings.INVITATION_CODE_KEYS.get(version)
    email = settings.INVITATION_EMAIL_KEYS.get(version)
    if not isinstance(code, str) or not isinstance(email, str):
        raise ImproperlyConfigured("Invitation HMAC keys are required for this version.")
    code, email = code.encode(), email.encode()
    if len(code) < 32 or len(email) < 32 or hmac.compare_digest(code, email):
        raise ImproperlyConfigured(
            "Invitation HMAC keys must be independent and at least 32 bytes."
        )
    return code, email


@sensitive_variables()
def _digest(key, value):
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()


@sensitive_variables()
def _email_digest(email, key):
    if not isinstance(email, str):
        raise InvitationError("INVITE_EMAIL_MISMATCH")
    try:
        normalized = User.objects.normalize_email(email)
        validate_email(normalized)
    except ValidationError:
        raise InvitationError("INVITE_EMAIL_MISMATCH") from None
    return _digest(key, normalized)


def _actor(actor):
    current = User.objects.filter(
        pk=getattr(actor, "pk", None), is_active=True, is_superuser=True, status=User.Status.ACTIVE
    ).first()
    if current is None:
        raise PermissionDenied("Active administrator required.")
    return current


def _audit(actor, invitation, action, old_values):
    values = {
        "invitation_id": invitation.pk,
        "state": invitation.state,
        "max_uses": invitation.max_uses,
    }
    ChangeLog.objects.create(
        actor=actor,
        subject="invitation",
        old_values=old_values,
        new_values=values,
        reason=f"Invitation {action}",
        request_id=uuid.uuid4(),
    )


@transaction.atomic
@sensitive_variables()
def issue(*, actor, max_uses=1, expires_at=None, bound_email=None, note=""):
    actor = _actor(actor)
    return _issue_internal(
        actor=actor,
        max_uses=max_uses,
        expires_at=expires_at,
        bound_email=bound_email,
        note=note,
        audit_reason="Invitation issued",
    )


@transaction.atomic
@sensitive_variables()
def issue_member_redeemed(*, member, note="Drumstick redemption"):
    """Issue a single-use invitation for an active member inside an economy transaction."""
    current = User.objects.filter(
        pk=getattr(member, "pk", None), is_active=True, status=User.Status.ACTIVE
    ).first()
    if current is None:
        raise PermissionDenied("Active member required.")
    return _issue_internal(
        actor=current,
        max_uses=1,
        expires_at=None,
        bound_email=None,
        note=note[:160],
        audit_reason="Member drumstick redemption",
    )


@sensitive_variables()
def _issue_internal(*, actor, max_uses, expires_at, bound_email, note, audit_reason):
    if type(max_uses) is not int or not 1 <= max_uses <= 2147483647:
        raise ValidationError("max_uses must be a positive integer.")
    if not isinstance(note, str) or len(note) > 160:
        raise ValidationError("note must be at most 160 characters.")
    if expires_at is not None and (
        not isinstance(expires_at, datetime)
        or timezone.is_naive(expires_at)
        or expires_at <= timezone.now()
    ):
        raise ValidationError("expires_at must be an aware future datetime.")
    version = settings.INVITATION_CURRENT_KEY_VERSION
    if type(version) is not int or not 1 <= version <= 32767:
        raise ImproperlyConfigured("Invalid invitation key version.")
    code_key, email_key = _keys(version)
    raw = f"{version}.{secrets.token_urlsafe(32)}"
    invitation = Invitation.objects.create(
        code_digest=_digest(code_key, raw),
        code_key_version=version,
        issuer=actor,
        max_uses=max_uses,
        expires_at=expires_at,
        note=note,
        bound_email_digest=_email_digest(bound_email, email_key)
        if bound_email is not None
        else None,
    )
    ChangeLog.objects.create(
        actor=actor,
        subject="invitation",
        old_values={},
        new_values={
            "invitation_id": invitation.pk,
            "state": invitation.state,
            "max_uses": invitation.max_uses,
        },
        reason=audit_reason,
        request_id=uuid.uuid4(),
    )
    return raw


@sensitive_variables()
def _find(raw, *, lock):
    if not isinstance(raw, str) or len(raw) > 49:
        raise InvitationError("INVITE_INVALID")
    match = re.fullmatch(r"([1-9][0-9]{0,4})\.([A-Za-z0-9_-]{43})", raw)
    if match is None or int(match[1]) > 32767:
        raise InvitationError("INVITE_INVALID")
    version = int(match[1])
    if version not in settings.INVITATION_CODE_KEYS:
        raise InvitationError("INVITE_INVALID")
    code_key, _ = _keys(version)
    query = Invitation.objects.select_for_update() if lock else Invitation.objects
    invitation = query.filter(code_digest=_digest(code_key, raw), code_key_version=version).first()
    if invitation is None:
        raise InvitationError("INVITE_INVALID")
    return invitation


@sensitive_variables()
def _validate(invitation, email):
    if invitation.state != Invitation.State.ACTIVE:
        raise InvitationError("INVITE_REVOKED")
    if invitation.expires_at is not None and invitation.expires_at <= timezone.now():
        raise InvitationError("INVITE_EXPIRED")
    if invitation.uses >= invitation.max_uses:
        raise InvitationError("INVITE_EXHAUSTED")
    _, email_key = _keys(invitation.code_key_version)
    if invitation.bound_email_digest and not hmac.compare_digest(
        invitation.bound_email_digest, _email_digest(email, email_key)
    ):
        raise InvitationError("INVITE_EMAIL_MISMATCH")
    return invitation


@sensitive_variables()
def precheck(raw, email):
    """Advisory only: does not reserve or consume any quota."""
    return _validate(_find(raw, lock=False), email)


def _require_transaction():
    if not transaction.get_connection().in_atomic_block:
        raise TransactionManagementError(
            "Invitation consumption requires the registration transaction."
        )


@sensitive_variables()
def lock_valid(raw, email):
    _require_transaction()
    return _validate(_find(raw, lock=True), email)


@sensitive_variables()
def redeem_locked(invitation, user, channel):
    """Called only by RegistrationService after locking the policy and creating the user."""
    _require_transaction()
    if channel not in Redemption.Channel.values:
        raise ValidationError("Invalid registration channel.")
    current = Invitation.objects.select_for_update().get(pk=invitation.pk)
    _validate(current, user.email)
    # A savepoint also protects callers that catch errors inside their outer transaction.
    with transaction.atomic():
        redemption = Redemption.objects.create(invitation=current, user=user, channel=channel)
        current.uses += 1
        current.save(update_fields=["uses", "updated_at"])
    return redemption


@transaction.atomic
def revoke(*, actor, invitation_id):
    actor = _actor(actor)
    invitation = Invitation.objects.select_for_update().filter(pk=invitation_id).first()
    if invitation is None:
        raise InvitationError("INVITE_INVALID")
    if invitation.state == Invitation.State.REVOKED:
        return invitation
    old = {
        "invitation_id": invitation.pk,
        "state": invitation.state,
        "max_uses": invitation.max_uses,
    }
    invitation.state = Invitation.State.REVOKED
    invitation.save(update_fields=["state", "updated_at"])
    _audit(actor, invitation, "revoked", old)
    return invitation
