from datetime import timedelta
from itertools import batched

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.media.models import Asset
from apps.media.storage import media_storage


class Command(BaseCommand):
    help = "Report old storage objects that lack a corresponding media asset."

    def add_arguments(self, parser):
        parser.add_argument("--min-age-hours", type=int, default=24)

    def handle(self, *args, **options):
        hours = options["min_age_hours"]
        if not 1 <= hours <= 87600:
            raise CommandError("Set a minimum age between 1 and 87600 hours.")
        cutoff = timezone.now() - timedelta(hours=hours)
        orphaned = 0
        try:
            old_keys = (
                key for key, modified in media_storage().iter_objects() if modified < cutoff
            )
            for keys in batched(old_keys, 500):
                known = set(Asset.objects.filter(storage_key__in=keys)
                            .values_list("storage_key", flat=True))
                orphaned += len(set(keys) - known)
        except OSError:
            raise CommandError("Could not complete object inventory.") from None
        self.stdout.write(f"Unreferenced media objects older than {hours} hours: {orphaned}.")
        if orphaned:
            raise CommandError("Media storage contains unreferenced objects.")
