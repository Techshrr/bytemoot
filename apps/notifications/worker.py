import logging
import uuid
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from apps.accounts.recovery import can_recover_password, eligible_users
from apps.accounts.verification import EmailVerificationError, issue_email_verification

from .event_types import MAIL_EVENTS
from .models import OutboxEvent
from .retry import MAX_ATTEMPTS, retry_at

logger = logging.getLogger(__name__)
LEASE = timedelta(minutes=5)


@transaction.atomic
def _claim():
    now = timezone.now()
    state = OutboxEvent.Status
    event = (
        OutboxEvent.objects.select_for_update(skip_locked=True)
        .filter(event_type__in=MAIL_EVENTS)
        .filter(
            Q(status=state.PENDING, next_attempt_at__lte=now)
            | Q(status=state.PROCESSING, lease_expires_at__lte=now)
        )
        .order_by("next_attempt_at", "created_at", "pk")
        .first()
    )
    if event is None:
        return None
    event.status = state.PROCESSING
    event.locked_by = uuid.uuid4().hex
    event.lease_expires_at = now + LEASE
    if event.attempts >= MAX_ATTEMPTS:
        event.status = state.FAILED
        event.locked_by = None
        event.lease_expires_at = None
    else:
        event.attempts += 1
    event.save(update_fields=["status", "locked_by", "lease_expires_at", "attempts"])
    return event


def _deliver(event, origin):
    if event.event_type == "account.password_reset_requested.v1":
        user = eligible_users().filter(pk=event.aggregate_id).first()
        if not can_recover_password(user):
            return
        token = default_token_generator.make_token(user)
        path = reverse("reset-password", args=[user.pk])
        link = origin + path + "#" + urlencode({"token": token})
        if send_mail("重置 ByteMoot 密码", link, None, [user.email]) != 1:
            raise RuntimeError("Password reset email was not accepted")
        return
    try:
        recipient, token = issue_email_verification(event.aggregate_id)
    except EmailVerificationError:
        return
    link = origin + reverse("verify-email") + "#" + urlencode({"token": token})
    if send_mail(
        "确认你的 ByteMoot 邮箱",
        f"请在 24 小时内打开此链接并提交确认：\n{link}\n",
        None, [recipient],
    ) != 1:
        raise RuntimeError("Verification email was not accepted")


def process_next_registration(origin):
    """Process one due registration event. SMTP delivery is at least once."""
    event = _claim()
    if event is None:
        return False
    if event.status == OutboxEvent.Status.FAILED:
        return True
    state = OutboxEvent.Status
    update = {"locked_by": None, "lease_expires_at": None}
    try:
        _deliver(event, origin)
    except Exception:
        logger.warning("Verification delivery failed for event %s", event.pk)
        if event.attempts >= MAX_ATTEMPTS:
            update["status"] = state.FAILED
        else:
            update["status"] = state.PENDING
            update["next_attempt_at"] = retry_at(event.attempts)
    else:
        update.update(status=state.DONE, processed_at=timezone.now())
    OutboxEvent.objects.filter(
        pk=event.pk, status=state.PROCESSING, locked_by=event.locked_by,
    ).update(**update)
    return True
