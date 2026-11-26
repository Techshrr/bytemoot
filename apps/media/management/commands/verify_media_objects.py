from django.core.management.base import BaseCommand, CommandError

from apps.media.models import Asset
from apps.media.storage import ObjectStat, media_storage


class Command(BaseCommand):
    help = "Check that active media objects match their database size and checksum."

    def handle(self, *args, **options):
        storage = media_storage()
        assets = (
            Asset.objects.filter(status=Asset.Status.ACTIVE)
            .order_by("pk")
            .values_list("pk", "storage_key", "size_bytes", "sha256")
        )
        checked = missing = mismatched = unreadable = 0
        for asset_id, key, size, digest in assets.iterator(chunk_size=500):
            checked += 1
            try:
                actual = storage.stat(key)
            except FileNotFoundError:
                missing += 1
                self.stderr.write(f"Missing object for asset {asset_id}.")
            except (OSError, ValueError):
                unreadable += 1
                self.stderr.write(f"Cannot read object for asset {asset_id}.")
            else:
                if actual != ObjectStat(size, digest):
                    mismatched += 1
                    self.stderr.write(f"Size or checksum mismatch for asset {asset_id}.")
        self.stdout.write(
            f"Checked {checked}; missing {missing}; mismatched {mismatched}; "
            f"unreadable {unreadable}."
        )
        if missing or mismatched or unreadable:
            raise CommandError("Active media objects failed verification.")
