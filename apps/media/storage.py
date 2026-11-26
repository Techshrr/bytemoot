import logging
import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from os import link
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO, Iterator, Protocol

from django.conf import settings
from django.core.files import File
from django.core.files.storage import FileSystemStorage
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ObjectStat:
    size_bytes: int
    sha256: str


class StoragePort(Protocol):
    def put_stream(self, key: str, source: BinaryIO) -> ObjectStat: ...
    def get_stream(self, key: str) -> BinaryIO: ...
    def delete(self, key: str) -> None: ...
    def exists(self, key: str) -> bool: ...
    def stat(self, key: str) -> ObjectStat: ...
    def iter_objects(self) -> Iterator[tuple[str, datetime]]: ...
    def copy_if_needed(self, key: str, target: "StoragePort") -> ObjectStat: ...


def validate_key(key):
    if not re.fullmatch(r"(?:avatar|attachment)/[0-9a-f]{32}", key):
        raise ValueError("Invalid media object key.")


def media_storage() -> StoragePort:
    return import_string(settings.MEDIA_STORAGE_BACKEND)()


def discard_uncommitted_object(storage, key):
    try:
        storage.delete(key)
    except OSError:
        logger.warning("Failed to remove uncommitted media; run check_media_orphans.")


class VerifiedStorage:
    def stat(self, key):
        digest = sha256()
        size = 0
        with self.get_stream(key) as source:
            for chunk in iter(lambda: source.read(65536), b""):
                digest.update(chunk)
                size += len(chunk)
        return ObjectStat(size, digest.hexdigest())

    def copy_if_needed(self, key, target):
        expected = self.stat(key)
        if target.exists(key):
            if target.stat(key) != expected:
                raise ValueError("Existing media object checksum differs.")
            return expected
        with self.get_stream(key) as stream:
            try:
                actual = target.put_stream(key, stream)
            except FileExistsError:
                if target.stat(key) != expected:
                    raise ValueError("Existing media object checksum differs.") from None
                return expected
        if actual != expected:
            target.delete(key)
            raise ValueError("Copied media object checksum differs.")
        return actual


class PrivateLocalStorage(VerifiedStorage):
    def __init__(self, root=None):
        self.backend = FileSystemStorage(
            location=settings.PRIVATE_MEDIA_ROOT if root is None else root,
            file_permissions_mode=0o600,
            directory_permissions_mode=0o700,
        )

    def put_stream(self, key, source):
        validate_key(key)
        destination = Path(self.backend.path(key))
        Path(self.backend.location).mkdir(mode=0o700, parents=True, exist_ok=True)
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        digest = sha256()
        size = 0
        temporary = NamedTemporaryFile(dir=destination.parent, prefix=".upload-", delete=False)
        try:
            with temporary:
                for chunk in File(source).chunks():
                    temporary.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            # A completed object becomes visible in one operation without replacing an existing key.
            link(temporary.name, destination)
        finally:
            Path(temporary.name).unlink()
        return ObjectStat(size, digest.hexdigest())

    def get_stream(self, key):
        validate_key(key)
        return self.backend.open(key, "rb")

    def delete(self, key):
        validate_key(key)
        self.backend.delete(key)

    def exists(self, key):
        validate_key(key)
        return self.backend.exists(key)

    def iter_objects(self):
        for prefix in ("avatar", "attachment"):
            try:
                _, files = self.backend.listdir(prefix)
            except FileNotFoundError:
                continue
            for filename in files:
                key = f"{prefix}/{filename}"
                try:
                    validate_key(key)
                    modified = self.backend.get_modified_time(key)
                except (FileNotFoundError, ValueError):
                    continue
                yield key, modified
