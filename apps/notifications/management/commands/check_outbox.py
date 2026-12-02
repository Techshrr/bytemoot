import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Case, Count, Min, Q, Value, When
from django.utils import timezone

from apps.notifications.event_types import MAIL_EVENTS, WORKER_EVENTS
from apps.notifications.models import OutboxEvent


class Command(BaseCommand):
    help = "Report runnable outbox backlog, failed tasks and expired leases."

    def add_arguments(self, parser):
        parser.add_argument("--max-due-age", type=int, default=300, help="Seconds before alerting.")
        parser.add_argument("--format", choices=("json", "prometheus"), default="json")
        parser.add_argument("--output-file", type=Path, help="Atomically replace a metrics file.")

    def handle(self, *args, **options):
        age_limit = options["max_due_age"]
        if age_limit < 1:
            raise CommandError("The maximum due age must be positive.")
        output_file = options["output_file"]
        if output_file is not None and options["format"] != "prometheus":
            raise CommandError("--output-file requires --format prometheus.")
        now = timezone.now()
        states = OutboxEvent.Status
        due = Q(status=states.PENDING, next_attempt_at__lte=now)
        rows = OutboxEvent.objects.filter(
            event_type__in=WORKER_EVENTS,
            status__in=[states.PENDING, states.PROCESSING, states.FAILED],
        ).annotate(worker=Case(
            When(event_type__in=MAIL_EVENTS, then=Value("mail")), default=Value("notification"),
        )).values("worker").annotate(
            pending=Count("pk", filter=Q(status=states.PENDING)),
            due=Count("pk", filter=due),
            failed=Count("pk", filter=Q(status=states.FAILED)),
            processing=Count("pk", filter=Q(status=states.PROCESSING)),
            retrying=Count("pk", filter=Q(status=states.PENDING, attempts__gt=0)),
            expired_leases=Count("pk", filter=Q(
                status=states.PROCESSING, lease_expires_at__lte=now,
            )),
            oldest_due=Min("next_attempt_at", filter=due),
        )
        counters = ("pending", "due", "failed", "processing", "retrying", "expired_leases")
        workers = {
            name: dict.fromkeys((*counters, "oldest_due_age_seconds"), 0)
            for name in ("mail", "notification")
        }
        for row in rows:
            oldest = row.pop("oldest_due")
            name = row.pop("worker")
            age = int((now - oldest).total_seconds()) if oldest else 0
            workers[name] = {**row, "oldest_due_age_seconds": age}
        age = max(worker["oldest_due_age_seconds"] for worker in workers.values())
        unknown_pending = OutboxEvent.objects.exclude(
            event_type__in=WORKER_EVENTS,
        ).filter(status__in=[states.PENDING, states.PROCESSING, states.FAILED]).count()
        summary = {name: sum(worker[name] for worker in workers.values()) for name in counters}
        summary.update(
            oldest_due_age_seconds=age,
            unknown_pending=unknown_pending,
            workers=workers,
        )
        if options["format"] == "prometheus":
            lines = []
            for metric in (*counters, "oldest_due_age_seconds"):
                metric_name = f"bytemoot_outbox_{metric}"
                lines.append(f"# TYPE {metric_name} gauge")
                for worker_name, values in workers.items():
                    lines.append(f'{metric_name}{{worker="{worker_name}"}} {values[metric]}')
            lines.append("# TYPE bytemoot_outbox_unknown_pending gauge")
            lines.append(f"bytemoot_outbox_unknown_pending {unknown_pending}")
            metrics = "\n".join(lines) + "\n"
            if output_file is None:
                self.stdout.write(metrics)
            else:
                self._write_snapshot(output_file, metrics)
        else:
            self.stdout.write(json.dumps(summary, sort_keys=True))
        if summary["failed"] or summary["expired_leases"] or unknown_pending or age >= age_limit:
            raise CommandError("Outbox requires attention.")

    def _write_snapshot(self, path, metrics):
        temporary = None
        try:
            with NamedTemporaryFile(
                dir=path.parent, prefix=".outbox-", suffix=".tmp", delete=False,
                mode="w", encoding="utf-8", newline="\n",
            ) as destination:
                temporary = Path(destination.name)
                destination.write(metrics)
            temporary.chmod(0o644)
            os.replace(temporary, path)
        except OSError:
            raise CommandError("Could not publish the metrics snapshot.") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
