"""The final authorization and transaction boundary for ordinary account creation."""

from dataclasses import dataclass

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from apps.invitations.errors import InvitationError
from apps.invitations.services import lock_valid, redeem_locked
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import RegistrationPolicy

from .models import User


class RegistrationError(Exception):
    """Internal error code; future HTTP adapters must provide neutral public messages."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class VerifiedSocialIdentity:
    """Identity obtained by internal code after validating a provider response."""

    provider: str
    subject: str
    email: str


SOCIAL_CHANNELS = {"google": User.Origin.GOOGLE, "github": User.Origin.GITHUB}


def find_social_login(identity):
    if not isinstance(identity, VerifiedSocialIdentity) or identity.provider not in SOCIAL_CHANNELS:
        return None
    account = (
        SocialAccount.objects.select_related("user")
        .filter(
            provider=identity.provider,
            uid=identity.subject,
        )
        .first()
    )
    if account and not account.user.is_active:
        raise RegistrationError("ACCOUNT_UNAVAILABLE")
    return account.user if account else None


class RegistrationService:
    @staticmethod
    @sensitive_variables()
    def register_email(*, username, email, password, invite_code=None):
        if not all(isinstance(value, str) for value in (username, email, password)):
            raise RegistrationError("INVALID_INPUT")
        user = User(username=username, email=email, created_via=User.Origin.EMAIL)
        try:
            user.clean()
            validate_password(password, user=user)
            user.set_password(password)
            # Database uniqueness is authoritative; do expensive hashing before locks.
            user.full_clean(validate_unique=False, validate_constraints=False)
        except ValidationError:
            raise RegistrationError("INVALID_INPUT") from None

        return RegistrationService._create(user, invite_code)

    @staticmethod
    @sensitive_variables()
    def register_social(*, identity, username, invite_code=None):
        if (
            not isinstance(identity, VerifiedSocialIdentity)
            or identity.provider not in SOCIAL_CHANNELS
            or not isinstance(identity.subject, str)
            or not 0 < len(identity.subject) <= 191
            or not isinstance(identity.email, str)
            or not isinstance(username, str)
        ):
            raise RegistrationError("INVALID_IDENTITY")
        user = User(
            username=username,
            email=identity.email,
            created_via=SOCIAL_CHANNELS[identity.provider],
            status=User.Status.ACTIVE,
            is_active=True,
        )
        user.set_unusable_password()
        try:
            user.full_clean(validate_unique=False, validate_constraints=False)
        except ValidationError:
            raise RegistrationError("INVALID_INPUT") from None
        return RegistrationService._create(user, invite_code, identity)

    @staticmethod
    @sensitive_variables()
    def _create(user, invite_code, identity=None):
        channel = user.created_via
        try:
            with transaction.atomic():
                policy = RegistrationPolicy.objects.select_for_update().filter(pk=1).first()
                if policy is None or policy.mode not in (
                    RegistrationPolicy.Mode.OPEN,
                    RegistrationPolicy.Mode.INVITE_ONLY,
                ):
                    raise RegistrationError("REGISTRATION_CLOSED")
                if not getattr(policy, f"{channel.lower()}_signup_enabled"):
                    raise RegistrationError("CHANNEL_DISABLED")
                invitation = None
                if policy.mode == RegistrationPolicy.Mode.INVITE_ONLY:
                    if not invite_code:
                        raise RegistrationError("INVITE_REQUIRED")
                    invitation = lock_valid(invite_code, user.email)
                # In OPEN mode optional invitations are ignored, per specification 03 §4.2.
                try:
                    with transaction.atomic():
                        user.save(force_insert=True)
                        EmailAddress.objects.create(
                            user=user,
                            email=user.email,
                            verified=identity is not None,
                            primary=True,
                        )
                        if identity is not None:
                            SocialAccount.objects.create(
                                user=user,
                                provider=identity.provider,
                                uid=identity.subject,
                            )
                except IntegrityError as exc:
                    # Do not disguise unrelated database or outbox failures as duplicates.
                    if getattr(exc.__cause__, "sqlstate", None) == "23505":
                        raise RegistrationError("IDENTITY_CONFLICT") from None
                    raise
                if invitation is not None:
                    redeem_locked(invitation, user, channel)
                OutboxEvent.objects.create(
                    event_type="account.registered.v1",
                    aggregate_type="user",
                    aggregate_id=user.pk,
                    payload={"user_id": user.pk, "channel": channel},
                    idempotency_key=f"account-registered:{user.pk}",
                )
                return user
        except InvitationError as exc:
            raise RegistrationError(exc.code) from None
