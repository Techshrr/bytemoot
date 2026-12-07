"""The final authorization and transaction boundary for ordinary account creation."""

from dataclasses import dataclass

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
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


@transaction.atomic
def admin_set_account_status(
    *, actor_id: int, target_user_id: int, status: str, reason: str
) -> User:
    """Superuser-only account suspend/activate service protecting the last active superuser."""
    from apps.siteconfig.models import ChangeLog

    from .security_events import record_security_event

    users = {
        u.pk: u
        for u in User.objects.select_for_update()
        .filter(pk__in=[actor_id, target_user_id])
        .order_by("pk")
    }
    actor, target = users.get(actor_id), users.get(target_user_id)
    if actor is None or not actor.is_active or not actor.is_superuser:
        raise PermissionDenied("需要有效超级管理员。")
    clean_reason = (reason or "").strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的操作说明。")
    if target is None or status not in (User.Status.ACTIVE, User.Status.SUSPENDED):
        raise ValidationError("无效的目标账户或状态。")
    if target.status == User.Status.CLOSED:
        raise ValidationError("已注销账号不可直接恢复或修改状态。")

    if target.is_superuser and status != User.Status.ACTIVE:
        active_su_ids = list(
            User.objects.select_for_update()
            .filter(is_superuser=True, is_active=True, status=User.Status.ACTIVE)
            .values_list("pk", flat=True)
        )
        if len(active_su_ids) <= 1:
            raise ValidationError("系统至少须保留一名有效超级管理员，禁止停用最后一个。")

    old_status, old_active = target.status, target.is_active
    target.status = status
    target.is_active = status == User.Status.ACTIVE
    if not target.is_active:
        target.revoke_sessions()
    target.save(update_fields=["status", "is_active", "session_revision", "updated_at"])
    record_security_event(
        target.pk,
        "SESSIONS_REVOKED",
        metadata={"by_admin": actor.pk, "new_status": status},
    )
    ChangeLog.objects.create(
        actor=actor,
        subject="account_suspension",
        old_values={"user_id": target.pk, "status": old_status, "is_active": old_active},
        new_values={"user_id": target.pk, "status": target.status, "is_active": target.is_active},
        reason=clean_reason,
    )
    return target


@transaction.atomic
def admin_set_superuser_flag(
    *, actor_id: int, target_user_id: int, enabled: bool, reason: str
) -> User:
    """Grant or revoke superuser privilege while protecting the last active superuser."""
    from apps.siteconfig.models import ChangeLog

    from .security_events import record_security_event

    users = {
        u.pk: u
        for u in User.objects.select_for_update()
        .filter(pk__in=[actor_id, target_user_id])
        .order_by("pk")
    }
    actor, target = users.get(actor_id), users.get(target_user_id)
    if actor is None or not actor.is_active or not actor.is_superuser:
        raise PermissionDenied("需要有效超级管理员。")
    clean_reason = (reason or "").strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的权限变更说明。")
    if target is None or target.status != User.Status.ACTIVE or not target.is_active:
        raise ValidationError("仅可对处于 ACTIVE 状态的账号调整超级管理员权限。")
    if actor.pk == target.pk and not enabled:
        raise ValidationError("不能由当前账户自行取消自身超级管理员权限。")

    if not enabled and target.is_superuser:
        active_su_ids = list(
            User.objects.select_for_update()
            .filter(is_superuser=True, is_active=True, status=User.Status.ACTIVE)
            .values_list("pk", flat=True)
        )
        if len(active_su_ids) <= 1:
            raise ValidationError("系统至少须保留一名有效超级管理员，禁止撤销最后一名。")

    old_su, old_staff = target.is_superuser, target.is_staff
    target.is_superuser = bool(enabled)
    target.is_staff = bool(enabled)
    target.revoke_sessions()
    target.save(update_fields=["is_superuser", "is_staff", "session_revision", "updated_at"])
    record_security_event(
        target.pk,
        "SESSIONS_REVOKED",
        metadata={"by_admin": actor.pk, "is_superuser": target.is_superuser},
    )
    ChangeLog.objects.create(
        actor=actor,
        subject="superuser_grant",
        old_values={"user_id": target.pk, "is_superuser": old_su, "is_staff": old_staff},
        new_values={
            "user_id": target.pk,
            "is_superuser": target.is_superuser,
            "is_staff": target.is_staff,
        },
        reason=clean_reason,
    )
    return target


@transaction.atomic
def admin_force_logout_user(*, actor_id: int, target_user_id: int, reason: str) -> User:
    """Revoke all active sessions of target user by rotating session_revision."""
    from apps.siteconfig.models import ChangeLog

    from .security_events import record_security_event

    users = {
        u.pk: u
        for u in User.objects.select_for_update()
        .filter(pk__in=[actor_id, target_user_id])
        .order_by("pk")
    }
    actor, target = users.get(actor_id), users.get(target_user_id)
    if actor is None or not actor.is_active or not actor.is_superuser:
        raise PermissionDenied("需要有效超级管理员。")
    clean_reason = (reason or "").strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的强制下线原因。")
    if target is None:
        raise ValidationError("未找到目标用户。")

    target.revoke_sessions()
    target.save(update_fields=["session_revision", "updated_at"])
    record_security_event(
        target.pk,
        "SESSIONS_REVOKED",
        metadata={"by_admin": actor.pk, "forced_logout": True},
    )
    ChangeLog.objects.create(
        actor=actor,
        subject="force_logout",
        old_values={"user_id": target.pk},
        new_values={"user_id": target.pk, "sessions_revoked": True},
        reason=clean_reason,
    )
    return target
