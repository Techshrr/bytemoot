import logging
import uuid
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from apps.accounts.login_code import unseal_login_code_payload
from apps.accounts.models import User
from apps.accounts.recovery import can_recover_password, eligible_users
from apps.accounts.verification import EmailVerificationError, issue_email_verification

from .event_types import MAIL_EVENTS
from .mail import MailService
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


def _active_recipient_email(user_id):
    return (
        User.objects.filter(pk=user_id, is_active=True)
        .values_list("email", flat=True)
        .first()
    )


def _deliver(event, origin):
    if event.event_type == "account.password_reset_requested.v1":
        user = eligible_users().filter(pk=event.aggregate_id).first()
        if not can_recover_password(user):
            return
        token = default_token_generator.make_token(user)
        path = reverse("reset-password", args=[user.pk])
        link = origin + path + "#" + urlencode({"token": token})
        MailService.send_password_reset(user.email, link)
        return
    if event.event_type == "account.login_code_requested.v1":
        unsealed = unseal_login_code_payload(event.payload or {})
        if unsealed:
            recipient, code = unsealed
            MailService.send_login_code(recipient, code)
        return
    if event.event_type == "account.provider_linked.v1":
        recipient = _active_recipient_email(event.aggregate_id)
        if recipient:
            MailService.send_provider_linked(recipient, event.payload.get("provider", ""))
        return
    if event.event_type == "account.provider_unlinked.v1":
        recipient = _active_recipient_email(event.aggregate_id)
        if recipient:
            MailService.send_provider_unlinked(recipient, event.payload.get("provider", ""))
        return
    if event.event_type == "moderation.content_hidden.v1":
        user_id = event.payload.get("author_id")
        recipient = _active_recipient_email(user_id) if user_id else None
        if recipient:
            MailService.send_moderation_hidden(
                recipient, target_kind=event.payload.get("target_kind", "topic"),
            )
        return
    if event.event_type == "escrow.status_changed.v1":
        payload = event.payload or {}
        recipient = _active_recipient_email(payload.get("recipient_id"))
        if recipient:
            detail_url = origin + reverse("escrow-detail", args=[event.aggregate_id])
            MailService.send_escrow_status(
                recipient,
                order_no=payload.get("order_no", ""),
                topic_title=payload.get("topic_title", ""),
                status_label=payload.get("status_label", ""),
                amount_display=payload.get("amount_display", ""),
                detail_url=detail_url,
                note=payload.get("note", ""),
            )
        return
    try:
        recipient, token = issue_email_verification(event.aggregate_id)
    except EmailVerificationError:
        return
    link = origin + reverse("verify-email") + "#" + urlencode({"token": token})
    MailService.send_verification(recipient, link)


def process_next_registration(origin):
    """Process one due mail event. SMTP delivery is at least once."""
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
        logger.warning("Mail delivery failed for event %s", event.pk)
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
