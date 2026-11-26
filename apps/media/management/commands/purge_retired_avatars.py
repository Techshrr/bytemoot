from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.accounts.models import Profile
from apps.media.models import Asset, AttachmentLink
from apps.media.storage import media_storage


class Command(BaseCommand):
    help = "Preview or purge unreferenced avatar files retired before a retention cutoff."

    def add_arguments(self, parser):
        parser.add_argument("--older-than-days", type=int, required=True)
        parser.add_argument("--apply", action="store_true", help="Delete the listed file objects.")

    def handle(self, *args, **options):
        age = options["older_than_days"]
        if not 1 <= age <= 36500:
            raise CommandError("Choose a retention cutoff between 1 and 36500 days.")
        cutoff = timezone.now() - timedelta(days=age)
        assets = (
            Asset.objects.filter(
                purpose=Asset.Purpose.AVATAR, status=Asset.Status.DELETED,
                deleted_at__lte=cutoff, storage_key__startswith="avatar/",
            )
            .filter(
                ~Exists(Profile.objects.filter(avatar_asset_id=OuterRef("pk"))),
                ~Exists(AttachmentLink.objects.filter(asset_id=OuterRef("pk"))),
            )
            .order_by("pk")
            .values_list("pk", "storage_key")
        )
        storage = media_storage()
        failures = 0
        count = 0
        for asset_id, key in assets.iterator(chunk_size=500):
            try:
                if not storage.exists(key):
                    continue
                if options["apply"]:
                    storage.delete(key)
            except (OSError, ValueError):
                failures += 1
                self.stderr.write(f"Could not process avatar asset {asset_id}.")
                continue
            count += 1
        verb = "Purged" if options["apply"] else "Eligible"
        self.stdout.write(f"{verb} avatar files: {count}")
        if failures:
            raise CommandError(f"{failures} avatar files could not be processed.")
