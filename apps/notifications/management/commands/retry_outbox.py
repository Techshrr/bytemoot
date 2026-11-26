from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.notifications.event_types import WORKER_EVENTS
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog


class Command(BaseCommand):
    help = "Requeue one failed outbox event after operator approval."

    def add_arguments(self, parser):
        parser.add_argument("event_id", type=UUID)
        parser.add_argument("--reason", required=True, help="Incident reference or reason.")

    @transaction.atomic
    def handle(self, *args, **options):
        reason = options["reason"].strip()
        if not reason or len(reason) > 500:
            raise CommandError("Provide a reason of 1 to 500 characters.")
        state = OutboxEvent.Status
        event = OutboxEvent.objects.select_for_update().filter(
            pk=options["event_id"], event_type__in=WORKER_EVENTS, status=state.FAILED,
        ).first()
        if event is None:
            raise CommandError("No supported failed event matched the ID.")
        attempts = event.attempts
        event.status = state.PENDING
        event.attempts = 0
        event.next_attempt_at = timezone.now()
        event.locked_by = event.lease_expires_at = event.processed_at = None
        event.save(update_fields=[
            "status", "attempts", "next_attempt_at",
            "locked_by", "lease_expires_at", "processed_at",
        ])
        ChangeLog.objects.create(
            subject="outbox.retry",
            old_values={"status": state.FAILED, "attempts": attempts},
            new_values={"event_id": str(event.pk), "status": state.PENDING, "attempts": 0},
            reason=reason,
        )
        return f"Requeued outbox event {event.pk}."
