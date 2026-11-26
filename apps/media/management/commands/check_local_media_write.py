from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.media.storage import PrivateLocalStorage


class Command(BaseCommand):
    help = "Check atomic media writes on the mounted local media filesystem."

    def handle(self, *args, **options):
        root = Path(settings.PRIVATE_MEDIA_ROOT)
        try:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".write-check-", dir=root) as directory:
                storage = PrivateLocalStorage(directory)
                key = "avatar/" + "0" * 32
                expected = storage.put_stream(key, BytesIO(b"ByteMoot local media check"))
                if storage.stat(key) != expected:
                    raise CommandError("Local media readback did not match the write.")
        except OSError as exc:
            raise CommandError(
                "Local media write check failed. Verify write access and hard-link support."
            ) from exc
        self.stdout.write("Local media write and readback passed.")
