from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.media.models import Asset
from apps.media.r2 import PrivateR2Storage
from apps.media.storage import ObjectStat, PrivateLocalStorage, media_storage


class Command(BaseCommand):
    help = "Verify active objects and optionally copy them between local storage and private R2."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Copy verified objects.")
        destination = parser.add_mutually_exclusive_group()
        destination.add_argument("--to-local", action="store_true", help="Copy from R2 to local.")
        destination.add_argument("--backup-directory", type=Path, help="Export to a directory.")

    def handle(self, *args, **options):
        source = media_storage()
        to_local = options["to_local"]
        backup = options["backup_directory"]
        if backup is None and isinstance(source, PrivateR2Storage) != to_local:
            raise CommandError("Select the correct source backend for the copy direction.")
        if backup is not None and isinstance(source, PrivateLocalStorage):
            source_root = Path(source.backend.location).resolve()
            backup = backup.resolve()
            if backup.is_relative_to(source_root) or source_root.is_relative_to(backup):
                raise CommandError("Use a backup directory separate from the active media tree.")
        target = None
        if options["apply"]:
            target = PrivateLocalStorage(backup) if to_local or backup else PrivateR2Storage()
        assets = (
            Asset.objects.filter(status=Asset.Status.ACTIVE)
            .order_by("pk").values_list("pk", "storage_key", "size_bytes", "sha256")
        )
        count = failures = 0
        for asset_id, key, size, digest in assets.iterator(chunk_size=500):
            expected = ObjectStat(size, digest)
            try:
                if source.stat(key) != expected:
                    raise ValueError("Source does not match metadata.")
                if target is not None:
                    source.copy_if_needed(key, target)
                    if target.stat(key) != expected:
                        raise ValueError("Destination does not match metadata.")
            except (OSError, ValueError):
                failures += 1
                self.stderr.write(f"Media verification or copy failed for asset {asset_id}.")
            else:
                count += 1
        verb = "Copied or verified" if target is not None else "Verified at source"
        self.stdout.write(f"{verb}: {count}. Failed: {failures}.")
        if failures:
            raise CommandError("Resolve media errors before switching storage.")
