from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.siteconfig.models import ChangeLog

from .models import User

MIN_PENDING_CLEANUP_HOURS = 24


@sensitive_variables("password")
@transaction.atomic
def close_account(*, user_id, password):
    user = (
        User.objects.select_for_update()
        .filter(
            pk=user_id,
            status=User.Status.ACTIVE,
            is_active=True,
            is_superuser=False,
        )
        .first()
    )
    if user is None:
        raise PermissionDenied()
    if not user.check_password(password):
        raise ValidationError("Invalid password.")
    user.status = User.Status.CLOSED
    user.is_active = False
    user.closed_at = timezone.now()
    user.set_unusable_password()
    user.revoke_sessions()
    user.save(
        update_fields=[
            "status", "is_active", "closed_at", "password", "session_revision", "updated_at",
        ]
    )
    ChangeLog.objects.create(
        actor=user,
        subject="account_closed",
        old_values={"status": User.Status.ACTIVE},
        new_values={"status": User.Status.CLOSED},
        reason="Self-service account closure",
    )


@transaction.atomic
def expire_pending_accounts(*, actor_username, reason, older_than_hours=72, limit=100, apply=False):
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason or len(reason) > 500:
        raise ValidationError("Provide a non-sensitive audit reason.")
    if not isinstance(older_than_hours, int) or older_than_hours < MIN_PENDING_CLEANUP_HOURS:
        raise ValidationError("Cutoff must be at least 24 hours.")
    if not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValidationError("Limit must be between 1 and 1000.")
    actor = (
        User.objects.select_for_update()
        .filter(username=actor_username, is_superuser=True, is_active=True)
        .first()
    )
    if actor is None:
        raise PermissionDenied("An active superuser is required.")
    now = timezone.now()
    cutoff = now - timedelta(hours=older_than_hours)
    eligible = User.objects.filter(
        status=User.Status.PENDING_VERIFICATION,
        is_active=False,
        is_superuser=False,
        date_joined__lte=cutoff,
    ).order_by("date_joined", "pk")
    if not apply:
        return {"eligible": eligible.count(), "closed": 0, "user_ids": []}
    # Lock rows without deleting accounts or refunding consumed invitation redemptions.
    users = list(eligible.select_for_update(skip_locked=True)[:limit])
    closed_ids = []
    for user in users:
        user.status = User.Status.CLOSED
        user.is_active = False
        user.closed_at = now
        user.set_unusable_password()
        user.save(update_fields=["status", "is_active", "closed_at", "password", "updated_at"])
        closed_ids.append(user.pk)
    if closed_ids:
        ChangeLog.objects.create(
            actor=actor,
            subject="pending_accounts_expired",
            old_values={"status": User.Status.PENDING_VERIFICATION},
            new_values={
                "status": User.Status.CLOSED,
                "count": len(closed_ids),
                "user_ids": closed_ids,
                "older_than_hours": older_than_hours,
            },
            reason=reason,
        )
    return {"eligible": len(closed_ids), "closed": len(closed_ids), "user_ids": closed_ids}
