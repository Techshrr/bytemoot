from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from apps.siteconfig.models import ChangeLog

from .models import User
from .services import SOCIAL_CHANNELS, VerifiedSocialIdentity


def _active_user(user_id):
    user = User.objects.select_for_update().filter(pk=user_id, is_active=True).first()
    if user is None:
        raise PermissionDenied()
    return user


@sensitive_variables()
@transaction.atomic
def link_identity(*, user_id, identity, auth_hash):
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


@sensitive_variables("password")
@transaction.atomic
def unlink_identity(*, user_id, account_id, password):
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
    ChangeLog.objects.create(
        actor=user,
        subject="social_identity_unlinked",
        old_values={"provider": provider},
        reason="User disconnected a provider",
    )
