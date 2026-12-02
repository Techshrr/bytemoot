import logging
import uuid
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.discussions.models import Reply, Topic
from apps.discussions.selectors import public_topics
from apps.interactions.models import TopicFollow

from .event_types import REPLY_CREATED
from .models import Notification, OutboxEvent
from .retry import MAX_ATTEMPTS, retry_at

logger = logging.getLogger(__name__)
LEASE = timedelta(minutes=5)


def visible_notifications(user_id):
    return (
        Notification.objects.filter(
            recipient_id=user_id,
            topic__in=public_topics(),
        )
        .filter(Q(reply__isnull=True) | Q(reply__status=Topic.Status.PUBLISHED))
        .select_related("topic")
        .order_by("-created_at", "-pk")
    )


@transaction.atomic
def _claim_reply_event():
    now = timezone.now()
    state = OutboxEvent.Status
    event = (
        OutboxEvent.objects.select_for_update(skip_locked=True)
        .filter(event_type=REPLY_CREATED)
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


def process_next_reply():
    event = _claim_reply_event()
    if event is None:
        return False
    if event.status == OutboxEvent.Status.FAILED:
        return True
    state = OutboxEvent.Status
    update = {"locked_by": None, "lease_expires_at": None}
    try:
        with transaction.atomic():
            _create_reply_notifications(event.aggregate_id)
    except DatabaseError:
        logger.warning("Notification delivery failed for event %s", event.pk)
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


def _create_reply_notifications(reply_id):
    reply = Reply.objects.filter(
        pk=reply_id,
        status=Topic.Status.PUBLISHED,
        topic__in=public_topics(),
    ).first()
    if reply:
        recipients = (
            TopicFollow.objects.filter(
                topic_id=reply.topic_id,
                user__is_active=True,
                created_at__lte=reply.created_at,
            )
            .exclude(user_id=reply.author_id)
            .values_list("user_id", flat=True)
        )
        batch = []
        for user_id in recipients.iterator(chunk_size=500):
            batch.append(
                Notification(
                    recipient_id=user_id,
                    actor_id=reply.author_id,
                    topic_id=reply.topic_id,
                    reply_id=reply.pk,
                    kind="REPLY",
                    idempotency_key=f"reply:{reply.pk}:{user_id}",
                )
            )
            if len(batch) == 500:
                Notification.objects.bulk_create(batch, ignore_conflicts=True)
                batch.clear()
        if batch:
            Notification.objects.bulk_create(batch, ignore_conflicts=True)
