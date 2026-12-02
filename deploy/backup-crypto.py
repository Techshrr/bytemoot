#!/usr/bin/env python3
"""ByteMoot BMENC1 chunked streaming AES-256-GCM (AEAD) backup encryption and safe tar extraction.

Security properties:
- Uses cryptography.hazmat.primitives.ciphers.aead.AESGCM and PBKDF2HMAC(SHA256) directly.
- Fresh CSPRNG 16-byte salt and 12-byte base nonce per backup (both all-zero rejected).
- Full 128-bit GCM authentication tag per chunk (never truncated).
- Strict monotonic chunk index XORed into base nonce guarantees unique nonces per derived key.
- Conservative per-key plaintext ceiling (64 GiB, ~2^32 AES blocks) maintains generous NIST
  SP 800-38D safety margin for a single derived AES-GCM key; larger datasets must be split across
  archives with fresh random salts.
- Every chunk's AAD binds the entire binary header (magic, version, KDF params, salt, base nonce,
  chunk size, authenticated metadata JSON) plus chunk_index and continuation/final flag.
- Authenticated metadata enforces required identity fields (backup_id, project, backup_kind,
  created_at_utc), non-future timestamps, optional WAL segment name binding, and explicit
  separation between fresh restores (--max-age-hours) and authorized --historical-restore.
- Rejects legacy unauthenticated OpenSSL CBC ('Salted__') archives with no automatic downgrade.
- Writes decrypted plaintext only to a 0600 temporary file and atomically promotes it AFTER
  every chunk tag, final flag, exact EOF, and metadata assertions succeed; cleans up on any error
  or termination signal (SIGINT/SIGTERM).
- Never accepts passphrases via CLI arguments; passphrases are read exclusively from a file.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import struct
import sys
import tarfile
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

MAGIC = b"BMENC1"
LEGACY_CBC_MAGIC = b"Salted__"
VERSION = 1
KDF_PBKDF2_SHA256 = 1

DEFAULT_ITERATIONS = 600_000
MIN_ITERATIONS = 600_000
MAX_ITERATIONS = 5_000_000

SALT_LEN = 16
NONCE_LEN = 12
KEY_LEN = 32
TAG_LEN = 16

DEFAULT_CHUNK_SIZE = 1_048_576  # 1 MiB
MIN_CHUNK_SIZE = 4_096  # 4 KiB
MAX_CHUNK_SIZE = 16_777_216  # 16 MiB
MAX_META_LEN = 4_096
MAX_CHUNKS = (1 << 32) - 1  # Hard counter limit preventing 32-bit overflow / nonce wrap.
# Conservative per-key plaintext ceiling (~2^32 128-bit AES blocks = 64 GiB) keeping generous
# safety margin under NIST SP 800-38D single-key invocation/GHASH bounds.
MAX_PLAINTEXT_BYTES_PER_KEY = 64 * 1024 * 1024 * 1024  # 64 GiB

FLAG_CONTINUATION = 0x00
FLAG_FINAL = 0x01
MIN_PASSPHRASE_BYTES = 16
REQUIRED_METADATA_FIELDS = ("backup_id", "project", "backup_kind", "created_at_utc")

FIXED_HEADER_STRUCT = struct.Struct(">6sBBI16s12sIH")
CHUNK_HEADER_STRUCT = struct.Struct(">BI")
CHUNK_AAD_TAIL_STRUCT = struct.Struct(">QB")

MAX_TAR_MEMBERS = 100_000
MAX_TAR_TOTAL_BYTES = 100 * 1024 * 1024 * 1024  # 100 GiB safety ceiling


class BackupCryptoError(Exception):
    """Base error for backup encryption, authentication, and extraction failures."""


class AuthenticationError(BackupCryptoError):
    """Raised when AEAD tag verification or header/metadata authenticity fails."""


class LegacyFormatError(BackupCryptoError):
    """Raised when an unauthenticated legacy OpenSSL CBC ('Salted__') file is encountered."""


@dataclass(frozen=True)
class BackupHeader:
    version: int
    kdf_id: int
    iterations: int
    salt: bytes
    base_nonce: bytes
    chunk_size: int
    metadata: dict[str, Any]
    raw_bytes: bytes


def _read_passphrase_file(path: Path) -> bytes:
    if not path.is_file():
        raise BackupCryptoError(f"Passphrase file not found: {path}")
    raw = path.read_bytes()
    passphrase = raw.rstrip(b"\r\n")
    if len(passphrase) < MIN_PASSPHRASE_BYTES:
        raise BackupCryptoError(
            f"Passphrase must be at least {MIN_PASSPHRASE_BYTES} bytes after stripping newlines."
        )
    return passphrase


def _derive_key(passphrase: bytes, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=KEY_LEN,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase)


def _chunk_nonce(base_nonce: bytes, chunk_index: int) -> bytes:
    if not 0 <= chunk_index < MAX_CHUNKS:
        raise BackupCryptoError(f"Chunk index out of bounds: {chunk_index}")
    mask = b"\x00\x00\x00\x00" + struct.pack(">Q", chunk_index)
    return bytes(a ^ b for a, b in zip(base_nonce, mask, strict=True))


def _chunk_aad(header_bytes: bytes, chunk_index: int, flag: int) -> bytes:
    return header_bytes + CHUNK_AAD_TAIL_STRUCT.pack(chunk_index, flag)


def _parse_iso_utc(raw: str) -> datetime:
    if not isinstance(raw, str) or not raw:
        raise BackupCryptoError("Missing or invalid created_at_utc timestamp in backup metadata.")
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise BackupCryptoError(f"Invalid ISO-8601 timestamp in backup metadata: {raw!r}") from exc
    if dt.tzinfo is None:
        raise BackupCryptoError("Backup metadata timestamp must include UTC timezone.")
    return dt.astimezone(UTC)


def _validate_metadata_expectations(
    metadata: dict[str, Any],
    *,
    expect_project: str | None = None,
    expect_kind: str | None = None,
    expect_backup_id: str | None = None,
    expect_wal_name: str | None = None,
    max_age_hours: float | None = None,
    min_created_at: str | None = None,
    historical_restore: bool = False,
    now_utc: datetime | None = None,
) -> None:
    for field in REQUIRED_METADATA_FIELDS:
        val = metadata.get(field)
        if not isinstance(val, str) or not val.strip():
            raise AuthenticationError(
                f"Missing required authenticated metadata field: {field!r}"
            )
    created = _parse_iso_utc(metadata["created_at_utc"])
    now = now_utc or datetime.now(UTC)
    if created > now + timedelta(minutes=5):
        raise AuthenticationError(
            f"Backup timestamp {created.isoformat()} is suspiciously in the future."
        )
    if expect_project and metadata.get("project") != expect_project:
        raise AuthenticationError(
            f"Backup project mismatch: expected {expect_project!r}, "
            f"got {metadata.get('project')!r}"
        )
    if expect_kind and metadata.get("backup_kind") != expect_kind:
        raise AuthenticationError(
            f"Backup kind mismatch: expected {expect_kind!r}, "
            f"got {metadata.get('backup_kind')!r}"
        )
    if expect_backup_id and metadata.get("backup_id") != expect_backup_id:
        raise AuthenticationError(
            f"Backup ID mismatch: expected {expect_backup_id!r}, "
            f"got {metadata.get('backup_id')!r}"
        )
    if expect_wal_name and metadata.get("wal_name") != expect_wal_name:
        raise AuthenticationError(
            f"WAL segment name mismatch: expected {expect_wal_name!r}, "
            f"got {metadata.get('wal_name')!r}"
        )
    if not historical_restore:
        if max_age_hours is not None:
            if max_age_hours <= 0:
                raise BackupCryptoError("max_age_hours must be positive.")
            age_limit = now - timedelta(hours=max_age_hours)
            if created < age_limit:
                raise AuthenticationError(
                    f"Backup {metadata.get('backup_id')} created at {created.isoformat()} "
                    f"exceeds max age of {max_age_hours}h (possible stale backup replay; "
                    "pass --historical-restore only for explicitly authorized historical recovery)."
                )
        if min_created_at is not None:
            floor_dt = _parse_iso_utc(min_created_at)
            if created < floor_dt:
                raise AuthenticationError(
                    f"Backup created at {created.isoformat()} is older than required "
                    f"minimum {floor_dt.isoformat()}."
                )


def _read_exact(stream, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        piece = stream.read(size - len(buf))
        if not piece:
            break
        buf.extend(piece)
    return bytes(buf)


def parse_header(stream) -> BackupHeader:
    lead = _read_exact(stream, len(MAGIC))
    if lead != MAGIC:
        rest = _read_exact(stream, max(0, len(LEGACY_CBC_MAGIC) - len(lead)))
        if (lead + rest).startswith(LEGACY_CBC_MAGIC):
            raise LegacyFormatError(
                "REFUSED: legacy unauthenticated OpenSSL CBC ('Salted__') backup detected. "
                "Automatic downgrade is strictly forbidden; see docs/31-BACKUP-AUTHENTICATED-"
                "ENCRYPTION-SPEC.md for explicit offline migration if recovering historical "
                "RC.1/RC.2 test archives."
            )
        raise BackupCryptoError("Invalid backup header magic (expected BMENC1).")

    tail_len = FIXED_HEADER_STRUCT.size - len(MAGIC)
    fixed_tail = _read_exact(stream, tail_len)
    if len(fixed_tail) != tail_len:
        raise BackupCryptoError("Truncated BMENC1 fixed header.")

    fixed_bytes = lead + fixed_tail
    magic, version, kdf_id, iterations, salt, base_nonce, chunk_size, meta_len = (
        FIXED_HEADER_STRUCT.unpack(fixed_bytes)
    )
    assert magic == MAGIC
    if version != VERSION:
        raise BackupCryptoError(f"Unsupported BMENC1 version: {version}")
    if kdf_id != KDF_PBKDF2_SHA256:
        raise BackupCryptoError(f"Unsupported KDF ID: {kdf_id}")
    if not (MIN_ITERATIONS <= iterations <= MAX_ITERATIONS):
        raise BackupCryptoError(
            f"PBKDF2 iteration count {iterations} outside allowed range "
            f"[{MIN_ITERATIONS}, {MAX_ITERATIONS}]."
        )
    if salt == b"\x00" * SALT_LEN:
        raise BackupCryptoError("Invalid all-zero salt in header.")
    if base_nonce == b"\x00" * NONCE_LEN:
        raise BackupCryptoError("Invalid all-zero base_nonce in header.")
    if not (MIN_CHUNK_SIZE <= chunk_size <= MAX_CHUNK_SIZE):
        raise BackupCryptoError(
            f"Chunk size {chunk_size} outside allowed range "
            f"[{MIN_CHUNK_SIZE}, {MAX_CHUNK_SIZE}]."
        )
    if meta_len == 0 or meta_len > MAX_META_LEN:
        raise BackupCryptoError(
            f"Header metadata length {meta_len} outside allowed range [1, {MAX_META_LEN}]."
        )

    meta_bytes = _read_exact(stream, meta_len)
    if len(meta_bytes) != meta_len:
        raise BackupCryptoError("Truncated BMENC1 header metadata.")
    try:
        metadata = json.loads(meta_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupCryptoError("Malformed UTF-8/JSON metadata in BMENC1 header.") from exc
    if not isinstance(metadata, dict):
        raise BackupCryptoError("BMENC1 header metadata must be a JSON object.")

    return BackupHeader(
        version=version,
        kdf_id=kdf_id,
        iterations=iterations,
        salt=salt,
        base_nonce=base_nonce,
        chunk_size=chunk_size,
        metadata=metadata,
        raw_bytes=fixed_bytes + meta_bytes,
    )


def _create_secure_temp(dest: Path) -> tuple[int, Path]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.tmp.", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
    except OSError:
        os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise
    return fd, tmp_path


class _TempFileGuard:
    """Guarantees temporary file removal on exceptions, SIGINT, or SIGTERM."""

    def __init__(self, dest: Path):
        self.dest = dest
        self.tmp_path: Path | None = None
        self.fh = None
        self._committed = False
        self._old_sigint = None
        self._old_sigterm = None

    def _handle_signal(self, signum, _frame):
        self.cleanup()
        raise KeyboardInterrupt(f"Interrupted by signal {signum}")

    def __enter__(self):
        fd, self.tmp_path = _create_secure_temp(self.dest)
        self.fh = os.fdopen(fd, "wb")
        try:
            self._old_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, self._handle_signal)
            if hasattr(signal, "SIGTERM"):
                self._old_sigterm = signal.getsignal(signal.SIGTERM)
                signal.signal(signal.SIGTERM, self._handle_signal)
        except ValueError:
            self._old_sigint = None
            self._old_sigterm = None
        return self

    def commit(self) -> None:
        assert self.fh is not None and self.tmp_path is not None
        self.fh.flush()
        os.fsync(self.fh.fileno())
        self.fh.close()
        self.fh = None
        os.replace(self.tmp_path, self.dest)
        if os.name != "nt":
            os.chmod(self.dest, 0o600)
        self._committed = True

    def cleanup(self) -> None:
        if self.fh is not None:
            try:
                self.fh.close()
            except OSError:
                pass
            self.fh = None
        if not self._committed and self.tmp_path is not None:
            try:
                self.tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is not None or not self._committed:
                self.cleanup()
        finally:
            if self._old_sigint is not None:
                signal.signal(signal.SIGINT, self._old_sigint)
            if self._old_sigterm is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, self._old_sigterm)
        return False


def encrypt_file(
    input_path: Path,
    output_path: Path,
    *,
    passphrase_file: Path,
    project: str,
    backup_kind: str = "full",
    backup_id: str | None = None,
    created_at_utc: str | None = None,
    image: str = "",
    wal_name: str = "",
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    iterations: int = DEFAULT_ITERATIONS,
    max_plaintext_bytes: int = MAX_PLAINTEXT_BYTES_PER_KEY,
) -> dict[str, Any]:
    if not input_path.is_file():
        raise BackupCryptoError(f"Input file not found: {input_path}")
    if input_path.stat().st_size > max_plaintext_bytes:
        raise BackupCryptoError(
            f"Input size {input_path.stat().st_size} exceeds per-key AES-GCM safety limit "
            f"({max_plaintext_bytes} bytes); split archive across fresh salts/keys."
        )
    if not (MIN_ITERATIONS <= iterations <= MAX_ITERATIONS):
        raise BackupCryptoError(
            f"Iterations {iterations} outside allowed range [{MIN_ITERATIONS}, {MAX_ITERATIONS}]."
        )
    if not (MIN_CHUNK_SIZE <= chunk_size <= MAX_CHUNK_SIZE):
        raise BackupCryptoError(
            f"Chunk size {chunk_size} outside allowed range [{MIN_CHUNK_SIZE}, {MAX_CHUNK_SIZE}]."
        )
    if not project:
        raise BackupCryptoError("project is required for authenticated backup metadata.")
    if backup_kind == "wal" and not wal_name:
        raise BackupCryptoError("wal_name is required when backup_kind='wal'.")

    passphrase = _read_passphrase_file(passphrase_file)
    salt = os.urandom(SALT_LEN)
    base_nonce = os.urandom(NONCE_LEN)
    key = _derive_key(passphrase, salt, iterations)
    aead = AESGCM(key)

    meta = {
        "backup_id": backup_id or str(uuid.uuid4()),
        "backup_kind": backup_kind,
        "created_at_utc": created_at_utc or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "project": project,
    }
    if image:
        meta["image"] = image
    if wal_name:
        meta["wal_name"] = wal_name
    meta_bytes = json.dumps(meta, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(meta_bytes) > MAX_META_LEN:
        raise BackupCryptoError("Serialized header metadata exceeds maximum allowed length.")

    fixed_header = FIXED_HEADER_STRUCT.pack(
        MAGIC,
        VERSION,
        KDF_PBKDF2_SHA256,
        iterations,
        salt,
        base_nonce,
        chunk_size,
        len(meta_bytes),
    )
    header_bytes = fixed_header + meta_bytes

    chunks_written = 0
    total_plaintext = 0
    with input_path.open("rb") as src, _TempFileGuard(output_path) as guard:
        assert guard.fh is not None
        guard.fh.write(header_bytes)

        current = src.read(chunk_size)
        if current == b"":
            nonce = _chunk_nonce(base_nonce, 0)
            aad = _chunk_aad(header_bytes, 0, FLAG_FINAL)
            ct = aead.encrypt(nonce, b"", aad)
            assert len(ct) == TAG_LEN
            guard.fh.write(CHUNK_HEADER_STRUCT.pack(FLAG_FINAL, len(ct)))
            guard.fh.write(ct)
            chunks_written = 1
        else:
            chunk_index = 0
            while True:
                if chunk_index >= MAX_CHUNKS:
                    raise BackupCryptoError("Backup exceeds maximum chunk count limit.")
                total_plaintext += len(current)
                if total_plaintext > max_plaintext_bytes:
                    raise BackupCryptoError("Backup exceeds per-key AES-GCM plaintext limit.")
                nxt = src.read(chunk_size)
                flag = FLAG_FINAL if nxt == b"" else FLAG_CONTINUATION
                nonce = _chunk_nonce(base_nonce, chunk_index)
                aad = _chunk_aad(header_bytes, chunk_index, flag)
                ct = aead.encrypt(nonce, current, aad)
                assert len(ct) == len(current) + TAG_LEN
                guard.fh.write(CHUNK_HEADER_STRUCT.pack(flag, len(ct)))
                guard.fh.write(ct)
                chunks_written += 1
                if flag == FLAG_FINAL:
                    break
                current = nxt
                chunk_index += 1

        guard.commit()

    return {
        "format": "BMENC1",
        "cipher": "AES-256-GCM",
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": iterations,
        "chunk_size": chunk_size,
        "chunks": chunks_written,
        "plaintext_bytes": total_plaintext,
        "ciphertext_bytes": output_path.stat().st_size,
        "metadata": meta,
    }


def _decrypt_or_verify(
    input_path: Path,
    output_path: Path | None,
    *,
    passphrase_file: Path,
    expect_project: str | None = None,
    expect_kind: str | None = None,
    expect_backup_id: str | None = None,
    expect_wal_name: str | None = None,
    max_age_hours: float | None = None,
    min_created_at: str | None = None,
    historical_restore: bool = False,
    now_utc: datetime | None = None,
    max_plaintext_bytes: int = MAX_PLAINTEXT_BYTES_PER_KEY,
) -> dict[str, Any]:
    if not input_path.is_file():
        raise BackupCryptoError(f"Encrypted backup file not found: {input_path}")
    passphrase = _read_passphrase_file(passphrase_file)

    with input_path.open("rb") as src:
        header = parse_header(src)
        key = _derive_key(passphrase, header.salt, header.iterations)
        aead = AESGCM(key)

        guard_ctx = _TempFileGuard(output_path) if output_path is not None else None
        chunks_read = 0
        total_plaintext = 0
        saw_final = False

        if guard_ctx is not None:
            guard_ctx.__enter__()
        try:
            chunk_index = 0
            while True:
                chunk_hdr = _read_exact(src, CHUNK_HEADER_STRUCT.size)
                if not chunk_hdr:
                    break
                if len(chunk_hdr) != CHUNK_HEADER_STRUCT.size:
                    raise BackupCryptoError("Truncated chunk framing header.")
                flag, ct_len = CHUNK_HEADER_STRUCT.unpack(chunk_hdr)
                if flag not in (FLAG_CONTINUATION, FLAG_FINAL):
                    raise BackupCryptoError(f"Invalid chunk flag byte: {flag:#x}")
                if not (TAG_LEN <= ct_len <= header.chunk_size + TAG_LEN):
                    raise BackupCryptoError(
                        f"Chunk ciphertext length {ct_len} outside valid range "
                        f"[{TAG_LEN}, {header.chunk_size + TAG_LEN}]."
                    )
                if chunk_index >= MAX_CHUNKS:
                    raise BackupCryptoError("Chunk count exceeds protocol limit.")

                ct = _read_exact(src, ct_len)
                if len(ct) != ct_len:
                    raise BackupCryptoError("Truncated chunk ciphertext/tag.")

                nonce = _chunk_nonce(header.base_nonce, chunk_index)
                aad = _chunk_aad(header.raw_bytes, chunk_index, flag)
                try:
                    pt = aead.decrypt(nonce, ct, aad)
                except InvalidTag as exc:
                    raise AuthenticationError(
                        f"AEAD authentication failed at chunk {chunk_index} "
                        "(wrong passphrase, modified header/ciphertext/tag, "
                        "or reordered/substituted chunk)."
                    ) from exc

                if flag == FLAG_CONTINUATION and len(pt) == 0:
                    raise BackupCryptoError("Empty non-final chunk is forbidden.")

                total_plaintext += len(pt)
                if total_plaintext > max_plaintext_bytes:
                    raise BackupCryptoError("Decrypted stream exceeds per-key plaintext limit.")

                if guard_ctx is not None:
                    assert guard_ctx.fh is not None
                    guard_ctx.fh.write(pt)
                chunks_read += 1

                if flag == FLAG_FINAL:
                    saw_final = True
                    trailing = src.read(1)
                    if trailing:
                        raise AuthenticationError(
                            "Trailing bytes detected after authenticated final chunk."
                        )
                    break
                chunk_index += 1

            if not saw_final or chunks_read == 0:
                raise AuthenticationError("Truncated backup stream: missing final chunk.")

            # Validate identity/freshness expectations AFTER cryptographic header auth succeeded.
            _validate_metadata_expectations(
                header.metadata,
                expect_project=expect_project,
                expect_kind=expect_kind,
                expect_backup_id=expect_backup_id,
                expect_wal_name=expect_wal_name,
                max_age_hours=max_age_hours,
                min_created_at=min_created_at,
                historical_restore=historical_restore,
                now_utc=now_utc,
            )

            if guard_ctx is not None:
                guard_ctx.commit()
        except BaseException:
            if guard_ctx is not None:
                guard_ctx.__exit__(*sys.exc_info())
            raise
        else:
            if guard_ctx is not None:
                guard_ctx.__exit__(None, None, None)

    return {
        "format": "BMENC1",
        "cipher": "AES-256-GCM",
        "iterations": header.iterations,
        "chunk_size": header.chunk_size,
        "chunks": chunks_read,
        "plaintext_bytes": total_plaintext,
        "historical_restore": historical_restore,
        "metadata": header.metadata,
    }


def decrypt_file(
    input_path: Path,
    output_path: Path,
    *,
    passphrase_file: Path,
    expect_project: str | None = None,
    expect_kind: str | None = None,
    expect_backup_id: str | None = None,
    expect_wal_name: str | None = None,
    max_age_hours: float | None = None,
    min_created_at: str | None = None,
    historical_restore: bool = False,
    now_utc: datetime | None = None,
    max_plaintext_bytes: int = MAX_PLAINTEXT_BYTES_PER_KEY,
) -> dict[str, Any]:
    return _decrypt_or_verify(
        input_path,
        output_path,
        passphrase_file=passphrase_file,
        expect_project=expect_project,
        expect_kind=expect_kind,
        expect_backup_id=expect_backup_id,
        expect_wal_name=expect_wal_name,
        max_age_hours=max_age_hours,
        min_created_at=min_created_at,
        historical_restore=historical_restore,
        now_utc=now_utc,
        max_plaintext_bytes=max_plaintext_bytes,
    )


def verify_file(
    input_path: Path,
    *,
    passphrase_file: Path,
    expect_project: str | None = None,
    expect_kind: str | None = None,
    expect_backup_id: str | None = None,
    expect_wal_name: str | None = None,
    max_age_hours: float | None = None,
    min_created_at: str | None = None,
    historical_restore: bool = False,
    now_utc: datetime | None = None,
    max_plaintext_bytes: int = MAX_PLAINTEXT_BYTES_PER_KEY,
) -> dict[str, Any]:
    return _decrypt_or_verify(
        input_path,
        None,
        passphrase_file=passphrase_file,
        expect_project=expect_project,
        expect_kind=expect_kind,
        expect_backup_id=expect_backup_id,
        expect_wal_name=expect_wal_name,
        max_age_hours=max_age_hours,
        min_created_at=min_created_at,
        historical_restore=historical_restore,
        now_utc=now_utc,
        max_plaintext_bytes=max_plaintext_bytes,
    )


def inspect_file(input_path: Path) -> dict[str, Any]:
    if not input_path.is_file():
        raise BackupCryptoError(f"Backup file not found: {input_path}")
    with input_path.open("rb") as src:
        header = parse_header(src)
    return {
        "format": "BMENC1",
        "authenticated": False,
        "version": header.version,
        "kdf_id": header.kdf_id,
        "iterations": header.iterations,
        "chunk_size": header.chunk_size,
        "metadata": header.metadata,
    }


def _validate_tar_member_name(name: str) -> PurePosixPath:
    if "\x00" in name:
        raise BackupCryptoError(f"Tar archive member contains NUL byte: {name!r}")
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise BackupCryptoError(f"Tar archive member uses absolute/drive path: {name!r}")
    parts = [p for p in PurePosixPath(normalized).parts if p != "."]
    if any(p == ".." for p in parts):
        raise BackupCryptoError(f"Tar archive path traversal detected: {name!r}")
    return PurePosixPath(*parts) if parts else PurePosixPath(".")


def safe_extract_tar(
    archive_path: Path,
    dest_dir: Path,
    *,
    max_members: int = MAX_TAR_MEMBERS,
    max_total_bytes: int = MAX_TAR_TOTAL_BYTES,
) -> list[str]:
    """Validate every tar member BEFORE extracting a single byte to disk."""
    if not archive_path.is_file():
        raise BackupCryptoError(f"Archive not found: {archive_path}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(dest_dir, 0o700)
    dest_root = dest_dir.resolve()

    extracted: list[str] = []
    with tarfile.open(archive_path, mode="r:gz") as tf:
        members = tf.getmembers()
        if len(members) > max_members:
            raise BackupCryptoError(
                f"Tar archive member count {len(members)} exceeds limit {max_members}."
            )
        total_bytes = 0
        validated: list[tuple[tarfile.TarInfo, Path]] = []
        for member in members:
            rel = _validate_tar_member_name(member.name)
            if member.issym() or member.islnk():
                raise BackupCryptoError(
                    f"Tar archive contains forbidden symlink/hardlink: {member.name!r}"
                )
            if not (member.isfile() or member.isdir()):
                raise BackupCryptoError(
                    f"Tar archive contains forbidden special file type: {member.name!r}"
                )
            if member.size < 0:
                raise BackupCryptoError(f"Negative file size in tar archive: {member.name!r}")
            total_bytes += member.size
            if total_bytes > max_total_bytes:
                raise BackupCryptoError(
                    f"Tar archive expanded size exceeds limit ({max_total_bytes} bytes)."
                )
            target = (dest_root / rel).resolve() if str(rel) != "." else dest_root
            if target != dest_root and not target.is_relative_to(dest_root):
                raise BackupCryptoError(f"Tar archive member escapes target dir: {member.name!r}")
            validated.append((member, target))

        for member, target in validated:
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                if os.name != "nt":
                    os.chmod(target, 0o700)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                src_fh = tf.extractfile(member)
                if src_fh is None:
                    raise BackupCryptoError(f"Unable to read regular file member: {member.name!r}")
                with src_fh, _TempFileGuard(target) as guard:
                    assert guard.fh is not None
                    while True:
                        buf = src_fh.read(65536)
                        if not buf:
                            break
                        guard.fh.write(buf)
                    guard.commit()
                extracted.append(str(target.relative_to(dest_root).as_posix()))

    return extracted


def _add_expectation_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--expect-project", default=None)
    parser.add_argument("--expect-kind", default=None)
    parser.add_argument("--expect-backup-id", default=None)
    parser.add_argument("--expect-wal-name", default=None)
    parser.add_argument("--max-age-hours", type=float, default=None)
    parser.add_argument("--min-created-at", default=None)
    parser.add_argument("--historical-restore", action="store_true", default=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    enc = sub.add_parser("encrypt", help="Encrypt a file with BMENC1 chunked AES-256-GCM.")
    enc.add_argument("--input", required=True, type=Path)
    enc.add_argument("--output", required=True, type=Path)
    enc.add_argument("--passphrase-file", required=True, type=Path)
    enc.add_argument("--project", required=True)
    enc.add_argument("--backup-kind", default="full")
    enc.add_argument("--backup-id", default=None)
    enc.add_argument("--created-at", default=None)
    enc.add_argument("--image", default="")
    enc.add_argument("--wal-name", default="")
    enc.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    enc.add_argument("--iterations", type=int, default=DEFAULT_ITERATIONS)

    dec = sub.add_parser("decrypt", help="Authenticate and decrypt a BMENC1 archive atomically.")
    dec.add_argument("--input", required=True, type=Path)
    dec.add_argument("--output", required=True, type=Path)
    dec.add_argument("--passphrase-file", required=True, type=Path)
    _add_expectation_args(dec)

    ver = sub.add_parser("verify", help="Verify full BMENC1 AEAD integrity without writing output.")
    ver.add_argument("--input", required=True, type=Path)
    ver.add_argument("--passphrase-file", required=True, type=Path)
    _add_expectation_args(ver)

    ins = sub.add_parser("inspect", help="Print unauthenticated BMENC1 header metadata.")
    ins.add_argument("--input", required=True, type=Path)

    ext = sub.add_parser(
        "safe-extract", help="Validate and safely extract a .tar.gz backup bundle."
    )
    ext.add_argument("--archive", required=True, type=Path)
    ext.add_argument("--dest-dir", required=True, type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "encrypt":
            result = encrypt_file(
                args.input,
                args.output,
                passphrase_file=args.passphrase_file,
                project=args.project,
                backup_kind=args.backup_kind,
                backup_id=args.backup_id,
                created_at_utc=args.created_at,
                image=args.image,
                wal_name=args.wal_name,
                chunk_size=args.chunk_size,
                iterations=args.iterations,
            )
        elif args.command == "decrypt":
            result = decrypt_file(
                args.input,
                args.output,
                passphrase_file=args.passphrase_file,
                expect_project=args.expect_project,
                expect_kind=args.expect_kind,
                expect_backup_id=args.expect_backup_id,
                expect_wal_name=args.expect_wal_name,
                max_age_hours=args.max_age_hours,
                min_created_at=args.min_created_at,
                historical_restore=args.historical_restore,
            )
        elif args.command == "verify":
            result = verify_file(
                args.input,
                passphrase_file=args.passphrase_file,
                expect_project=args.expect_project,
                expect_kind=args.expect_kind,
                expect_backup_id=args.expect_backup_id,
                expect_wal_name=args.expect_wal_name,
                max_age_hours=args.max_age_hours,
                min_created_at=args.min_created_at,
                historical_restore=args.historical_restore,
            )
        elif args.command == "inspect":
            result = inspect_file(args.input)
        else:
            files = safe_extract_tar(args.archive, args.dest_dir)
            result = {"extracted_count": len(files)}
    except BackupCryptoError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
