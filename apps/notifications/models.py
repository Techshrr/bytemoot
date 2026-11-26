import uuid

from django.db import models
from django.utils import timezone


class Notification(models.Model):
    recipient = models.ForeignKey("accounts.User", on_delete=models.RESTRICT, related_name="+")
    actor = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    kind = models.CharField(max_length=48)
    topic = models.ForeignKey("discussions.Topic", on_delete=models.RESTRICT, null=True)
    reply = models.ForeignKey("discussions.Reply", on_delete=models.RESTRICT, null=True)
    payload = models.JSONField(default=dict)
    idempotency_key = models.CharField(max_length=120, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "notifications_notification"
        indexes = [
            models.Index(
                fields=["recipient", "read_at", "-created_at"], name="idx_notification_inbox"
            )
        ]


class OutboxEvent(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING"
        PROCESSING = "PROCESSING"
        DONE = "DONE"
        FAILED = "FAILED"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_type = models.CharField(max_length=96)
    aggregate_type = models.CharField(max_length=32)
    aggregate_id = models.BigIntegerField()
    payload = models.JSONField(default=dict)
    idempotency_key = models.CharField(max_length=120, unique=True)
    status = models.CharField(max_length=16, choices=Status, default=Status.PENDING)
    locked_by = models.CharField(max_length=96, null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    attempts = models.IntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "notifications_outbox_event"
        indexes = [
            models.Index(fields=["status", "next_attempt_at", "created_at"], name="idx_outbox_poll")
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(attempts__gte=0), name="outbox_attempts_nonnegative"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["PENDING", "PROCESSING", "DONE", "FAILED"]),
                name="outbox_status_valid",
            ),
        ]
