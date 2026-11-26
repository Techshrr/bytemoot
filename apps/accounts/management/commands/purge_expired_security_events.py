from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import SecurityEvent


class Command(BaseCommand):
    help = "Preview or remove a batch of expired account security events."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=1000)

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 10000:
            raise CommandError("Limit must be between 1 and 10000.")
        cutoff = timezone.now()
        expired = SecurityEvent.objects.filter(expires_at__lte=cutoff).order_by("expires_at", "pk")
        if not options["apply"]:
            return f"Expired security events: {expired.count()}."
        with transaction.atomic():
            batch = expired.select_for_update(skip_locked=True).values_list("pk", flat=True)
            ids = list(batch[:limit])
            removed, _ = SecurityEvent.objects.filter(pk__in=ids, expires_at__lte=cutoff).delete()
        return f"Removed expired security events: {removed}."
