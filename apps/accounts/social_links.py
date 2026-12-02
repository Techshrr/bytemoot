from uuid import uuid4

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog

from .models import SecurityEvent, User
from .security_events import record_security_event
from .services import SOCIAL_CHANNELS, VerifiedSocialIdentity


def _active_user(user_id):
    user = User.objects.select_for_update().filter(pk=user_id, is_active=True).first()
    if user is None:
        raise PermissionDenied()
    return user


@sensitive_variables()
@transaction.atomic
def link_identity(*, user_id, identity, auth_hash, address=None):
    user = _active_user(user_id)
    if not constant_time_compare(user.get_session_auth_hash(), auth_hash):
        raise PermissionDenied()
    if not isinstance(identity, VerifiedSocialIdentity) or identity.provider not in SOCIAL_CHANNELS:
        raise ValidationError("Invalid provider identity.")
    existing = SocialAccount.objects.filter(user=user, provider=identity.provider).first()
    if existing:
        if existing.uid == identity.subject:
            return
        raise ValidationError("A different identity is already connected.")
    try:
        with transaction.atomic():
            SocialAccount.objects.create(
                user=user, provider=identity.provider, uid=identity.subject
            )
    except IntegrityError:
        raise ValidationError("This identity cannot be connected.") from None
    ChangeLog.objects.create(
        actor=user,
        subject="social_identity_linked",
        new_values={"provider": identity.provider},
        reason="User connected a provider",
    )
    record_security_event(user.pk, SecurityEvent.Kind.SOCIAL_LINKED, address=address)
    OutboxEvent.objects.create(
        event_type="account.provider_linked.v1",
        aggregate_type="user",
        aggregate_id=user.pk,
        payload={"provider": identity.provider},
        idempotency_key=f"provider-linked:{user.pk}:{identity.provider}:{uuid4().hex}",
    )


@sensitive_variables("password")
@transaction.atomic
def unlink_identity(*, user_id, account_id, password, address=None):
    user = _active_user(user_id)
    if not user.check_password(password):
        raise ValidationError("Invalid password.")
    if not EmailAddress.objects.filter(
        user=user,
        verified=True,
        primary=True,
        email=user.email,
    ).exists():
        raise ValidationError("A verified password login is required before disconnecting.")
    account = SocialAccount.objects.filter(user=user, pk=account_id).first()
    if account is None:
        raise PermissionDenied()
    provider = account.provider
    account.delete()
    user.revoke_sessions()
    user.save(update_fields=["session_revision", "updated_at"])
    ChangeLog.objects.create(
        actor=user,
        subject="social_identity_unlinked",
        old_values={"provider": provider},
        reason="User disconnected a provider",
    )
    record_security_event(user.pk, SecurityEvent.Kind.SOCIAL_UNLINKED, address=address)
    OutboxEvent.objects.create(
        event_type="account.provider_unlinked.v1",
        aggregate_type="user",
        aggregate_id=user.pk,
        payload={"provider": provider},
        idempotency_key=f"provider-unlinked:{user.pk}:{provider}:{uuid4().hex}",
    )
    return user


@sensitive_variables("password")
@transaction.atomic
def revoke_other_sessions(*, user_id, password, address=None):
    user = _active_user(user_id)
    if not user.check_password(password):
        raise ValidationError("Invalid password.")
    user.revoke_sessions()
    user.save(update_fields=["session_revision", "updated_at"])
    ChangeLog.objects.create(
        actor=user,
        subject="sessions_revoked",
        reason="User revoked other active sessions",
    )
    record_security_event(user.pk, SecurityEvent.Kind.SESSIONS_REVOKED, address=address)
    return user
