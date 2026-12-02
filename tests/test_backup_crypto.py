"""Comprehensive cryptographic, tamper, boundary, safe-extract, and cleanup tests for BMENC1."""

from __future__ import annotations

import errno
import hashlib
import importlib.util
import io
import os
import sys
import tarfile
import time
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_crypto():
    spec = importlib.util.spec_from_file_location("backup_crypto", ROOT / "deploy/backup-crypto.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


CRYPTO = _load_crypto()


def _passphrase_file(tmp_path: Path, name: str = "pass.txt", value: str = "") -> Path:
    path = tmp_path / name
    secret = value or "correct-horse-battery-staple-2026-bytemoot"
    path.write_text(secret + "\n", encoding="utf-8")
    return path


def _split_bmenc1_parts(data: bytes) -> tuple[bytes, list[tuple[int, int, bytes]]]:
    fixed = data[: CRYPTO.FIXED_HEADER_STRUCT.size]
    _, _, _, _, _, _, _, meta_len = CRYPTO.FIXED_HEADER_STRUCT.unpack(fixed)
    header_end = CRYPTO.FIXED_HEADER_STRUCT.size + meta_len
    header = data[:header_end]
    chunks: list[tuple[int, int, bytes]] = []
    pos = header_end
    while pos < len(data):
        flag, ct_len = CRYPTO.CHUNK_HEADER_STRUCT.unpack(
            data[pos : pos + CRYPTO.CHUNK_HEADER_STRUCT.size]
        )
        pos += CRYPTO.CHUNK_HEADER_STRUCT.size
        ct = data[pos : pos + ct_len]
        pos += ct_len
        chunks.append((flag, ct_len, ct))
    return header, chunks


def _reassemble(header: bytes, chunks: list[tuple[int, int, bytes]]) -> bytes:
    out = bytearray(header)
    for flag, ct_len, ct in chunks:
        out.extend(CRYPTO.CHUNK_HEADER_STRUCT.pack(flag, ct_len))
        out.extend(ct)
    return bytes(out)


@pytest.mark.parametrize(
    ("label", "size", "chunk_size", "expected_chunks"),
    [
        ("empty", 0, 4096, 1),
        ("single-small", 123, 4096, 1),
        ("exact-one-chunk", 4096, 4096, 1),
        ("one-chunk-plus-1", 4097, 4096, 2),
        ("exact-two-chunks", 8192, 4096, 2),
        ("multi-chunk", 4096 * 4 + 317, 4096, 5),
    ],
)
def test_bmenc1_roundtrip_boundaries_and_fresh_randomness(
    tmp_path, label, size, chunk_size, expected_chunks
):
    pf = _passphrase_file(tmp_path)
    src = tmp_path / f"{label}.bin"
    payload = os.urandom(size) if size else b""
    src.write_bytes(payload)

    enc1 = tmp_path / f"{label}-1.enc"
    enc2 = tmp_path / f"{label}-2.enc"
    info1 = CRYPTO.encrypt_file(
        src, enc1, passphrase_file=pf, project="bytemoot-staging", chunk_size=chunk_size
    )
    info2 = CRYPTO.encrypt_file(
        src, enc2, passphrase_file=pf, project="bytemoot-staging", chunk_size=chunk_size
    )
    assert info1["chunks"] == expected_chunks
    assert info1["plaintext_bytes"] == size
    # Fresh salt & base nonce on every encryption -> distinct ciphertext and backup_id.
    assert enc1.read_bytes() != enc2.read_bytes()
    assert info1["metadata"]["backup_id"] != info2["metadata"]["backup_id"]

    dec = tmp_path / f"{label}.dec"
    dec_info = CRYPTO.decrypt_file(
        enc1,
        dec,
        passphrase_file=pf,
        expect_project="bytemoot-staging",
        expect_kind="full",
        expect_backup_id=info1["metadata"]["backup_id"],
        max_age_hours=1.0,
    )
    assert dec_info["chunks"] == expected_chunks
    assert dec.read_bytes() == payload
    # verify_file authenticates in-memory without creating plaintext files.
    ver_info = CRYPTO.verify_file(enc1, passphrase_file=pf, expect_project="bytemoot-staging")
    assert ver_info["plaintext_bytes"] == size


def test_bmenc1_wrong_passphrase_and_weak_passphrase_rejected(tmp_path):
    pf_good = _passphrase_file(tmp_path, "good.pass", "strong-passphrase-good-123456")
    pf_bad = _passphrase_file(tmp_path, "bad.pass", "strong-passphrase-wrong-987654")
    pf_short = _passphrase_file(tmp_path, "short.pass", "too-short")

    src = tmp_path / "data.bin"
    src.write_bytes(b"secret-backup-content")
    enc = tmp_path / "data.enc"

    with pytest.raises(CRYPTO.BackupCryptoError, match="at least 16 bytes"):
        CRYPTO.encrypt_file(src, enc, passphrase_file=pf_short, project="bytemoot-staging")

    CRYPTO.encrypt_file(src, enc, passphrase_file=pf_good, project="bytemoot-staging")
    dec = tmp_path / "data.dec"
    with pytest.raises(CRYPTO.AuthenticationError):
        CRYPTO.decrypt_file(enc, dec, passphrase_file=pf_bad)
    assert not dec.exists()
    assert not list(tmp_path.glob(".data.dec.tmp.*"))


def test_bmenc1_rejects_header_ciphertext_and_tag_bit_flips(tmp_path):
    pf = _passphrase_file(tmp_path)
    src = tmp_path / "payload.bin"
    src.write_bytes(os.urandom(10_000))
    enc = tmp_path / "payload.enc"
    CRYPTO.encrypt_file(src, enc, passphrase_file=pf, project="bytemoot-staging", chunk_size=4096)
    original = enc.read_bytes()
    header, chunks = _split_bmenc1_parts(original)

    # 1. Flip 1 bit inside authenticated header metadata JSON (keeping valid JSON syntax).
    bad_meta = bytearray(header)
    idx = bad_meta.rfind(b"staging")
    bad_meta[idx] = ord("S")
    (tmp_path / "tampered_meta.enc").write_bytes(_reassemble(bytes(bad_meta), chunks))
    with pytest.raises(CRYPTO.AuthenticationError):
        CRYPTO.verify_file(tmp_path / "tampered_meta.enc", passphrase_file=pf)

    # 2. Flip 1 bit in chunk 1 ciphertext body.
    c0, c1, c2 = chunks
    bad_ct = bytearray(c1[2])
    bad_ct[10] ^= 0x01
    tampered_ct = _reassemble(header, [c0, (c1[0], c1[1], bytes(bad_ct)), c2])
    (tmp_path / "tampered_ct.enc").write_bytes(tampered_ct)
    dec = tmp_path / "should_not_exist.dec"
    with pytest.raises(CRYPTO.AuthenticationError):
        CRYPTO.decrypt_file(tmp_path / "tampered_ct.enc", dec, passphrase_file=pf)
    assert not dec.exists()
    assert not list(tmp_path.glob(".should_not_exist.dec.tmp.*"))

    # 3. Flip 1 bit in the 128-bit GCM authentication tag of the final chunk.
    bad_tag = bytearray(c2[2])
    bad_tag[-1] ^= 0x80
    tampered_tag = _reassemble(header, [c0, c1, (c2[0], c2[1], bytes(bad_tag))])
    (tmp_path / "tampered_tag.enc").write_bytes(tampered_tag)
    with pytest.raises(CRYPTO.AuthenticationError):
        CRYPTO.verify_file(tmp_path / "tampered_tag.enc", passphrase_file=pf)


def test_bmenc1_rejects_reordering_duplication_deletion_truncation_cross_sub_and_trailing(tmp_path):
    pf = _passphrase_file(tmp_path)
    src1 = tmp_path / "b1.bin"
    src2 = tmp_path / "b2.bin"
    src1.write_bytes(b"A" * 4096 + b"B" * 4096 + b"C" * 2048)
    src2.write_bytes(b"X" * 4096 + b"Y" * 4096 + b"Z" * 2048)
    enc1 = tmp_path / "b1.enc"
    enc2 = tmp_path / "b2.enc"
    CRYPTO.encrypt_file(src1, enc1, passphrase_file=pf, project="bytemoot-staging", chunk_size=4096)
    CRYPTO.encrypt_file(src2, enc2, passphrase_file=pf, project="bytemoot-staging", chunk_size=4096)

    h1, [c0, c1, c2] = _split_bmenc1_parts(enc1.read_bytes())
    _, [d0, d1, d2] = _split_bmenc1_parts(enc2.read_bytes())

    cases = {
        "reordered": _reassemble(h1, [c1, c0, c2]),
        "duplicated": _reassemble(h1, [c0, c0, c1, c2]),
        "deleted_middle": _reassemble(h1, [c0, c2]),
        "truncated_no_final": _reassemble(h1, [c0, c1]),
        "truncated_flipped_flag": _reassemble(h1, [c0, (CRYPTO.FLAG_FINAL, c1[1], c1[2])]),
        "cross_backup_chunk_sub": _reassemble(h1, [c0, d1, c2]),
        "trailing_byte_injection": enc1.read_bytes() + b"\x00",
        "trailing_chunk_injection": _reassemble(h1, [c0, c1, c2, c2]),
    }
    for name, raw in cases.items():
        path = tmp_path / f"{name}.enc"
        path.write_bytes(raw)
        dec = tmp_path / f"{name}.dec"
        with pytest.raises(CRYPTO.AuthenticationError, match=r".+"):
            CRYPTO.decrypt_file(path, dec, passphrase_file=pf)
        assert not dec.exists(), f"{name} unexpectedly left decrypted output!"


def test_bmenc1_rejects_malformed_header_parameters_and_dos_bounds(tmp_path):
    pf = _passphrase_file(tmp_path)
    src = tmp_path / "ok.bin"
    src.write_bytes(b"hello world")
    enc = tmp_path / "ok.enc"
    CRYPTO.encrypt_file(src, enc, passphrase_file=pf, project="bytemoot-staging", chunk_size=4096)
    raw = enc.read_bytes()
    hdr, chunks = _split_bmenc1_parts(raw)
    pack = CRYPTO.FIXED_HEADER_STRUCT.pack
    magic, ver, kdf, iters, salt, nonce, csize, mlen = CRYPTO.FIXED_HEADER_STRUCT.unpack(
        hdr[: CRYPTO.FIXED_HEADER_STRUCT.size]
    )
    meta = hdr[CRYPTO.FIXED_HEADER_STRUCT.size :]

    bad_headers = [
        ("bad_magic", pack(b"WRONG!", ver, kdf, iters, salt, nonce, csize, mlen)),
        ("bad_version", pack(magic, 9, kdf, iters, salt, nonce, csize, mlen)),
        ("bad_kdf", pack(magic, ver, 9, iters, salt, nonce, csize, mlen)),
        ("low_iters", pack(magic, ver, kdf, 1000, salt, nonce, csize, mlen)),
        ("dos_iters", pack(magic, ver, kdf, 99_000_000, salt, nonce, csize, mlen)),
        ("zero_salt", pack(magic, ver, kdf, iters, b"\x00" * 16, nonce, csize, mlen)),
        ("tiny_chunk", pack(magic, ver, kdf, iters, salt, nonce, 128, mlen)),
        ("huge_chunk", pack(magic, ver, kdf, iters, salt, nonce, 100_000_000, mlen)),
        ("huge_meta", pack(magic, ver, kdf, iters, salt, nonce, csize, 9999)),
    ]
    for name, bad_fixed in bad_headers:
        p = tmp_path / f"{name}.enc"
        p.write_bytes(_reassemble(bad_fixed + meta, chunks))
        with pytest.raises(CRYPTO.BackupCryptoError):
            CRYPTO.verify_file(p, passphrase_file=pf)

    # Oversized chunk ct_len (> chunk_size + TAG_LEN) and short ct_len (< TAG_LEN) rejected early.
    for name, bad_ct_len in (("short_ct", 8), ("huge_ct", csize + CRYPTO.TAG_LEN + 1)):
        p = tmp_path / f"{name}.enc"
        chunk_hdr = CRYPTO.CHUNK_HEADER_STRUCT.pack(CRYPTO.FLAG_FINAL, bad_ct_len)
        p.write_bytes(hdr + chunk_hdr + b"x" * 32)
        with pytest.raises(CRYPTO.BackupCryptoError):
            CRYPTO.verify_file(p, passphrase_file=pf)

    # Invalid chunk flag byte rejected.
    p = tmp_path / "bad_flag.enc"
    p.write_bytes(hdr + CRYPTO.CHUNK_HEADER_STRUCT.pack(0x02, 16) + b"x" * 16)
    with pytest.raises(CRYPTO.BackupCryptoError):
        CRYPTO.verify_file(p, passphrase_file=pf)

    # Zero meta_len, zero base_nonce, truncated header/meta, invalid UTF-8, non-dict JSON.
    extra_malformed = [
        ("zero_meta_len", pack(magic, ver, kdf, iters, salt, nonce, csize, 0)),
        ("zero_base_nonce", pack(magic, ver, kdf, iters, salt, b"\x00" * 12, csize, mlen) + meta),
        ("truncated_fixed_header", hdr[:20]),
        ("truncated_meta", hdr[:-3]),
        (
            "invalid_utf8_meta",
            pack(magic, ver, kdf, iters, salt, nonce, csize, 4) + b"\xff\xfe\xfd\xfc",
        ),
        (
            "non_object_json_meta",
            pack(magic, ver, kdf, iters, salt, nonce, csize, 2) + b"[]",
        ),
    ]
    for name, raw_bad in extra_malformed:
        p = tmp_path / f"{name}.enc"
        p.write_bytes(raw_bad)
        with pytest.raises(CRYPTO.BackupCryptoError):
            CRYPTO.verify_file(p, passphrase_file=pf)


def test_bmenc1_rejects_empty_continuation_chunk_and_plaintext_ceiling(tmp_path):
    pf = _passphrase_file(tmp_path)
    # Build a cryptographically valid BMENC1 stream whose chunk 0 is FLAG_CONTINUATION with b"".
    salt = os.urandom(CRYPTO.SALT_LEN)
    base_nonce = os.urandom(CRYPTO.NONCE_LEN)
    meta_bytes = (
        b'{"backup_id":"b-empty-cont","backup_kind":"full",'
        b'"created_at_utc":"2026-10-16T00:00:00Z","project":"bytemoot-staging"}'
    )
    fixed = CRYPTO.FIXED_HEADER_STRUCT.pack(
        CRYPTO.MAGIC,
        CRYPTO.VERSION,
        CRYPTO.KDF_PBKDF2_SHA256,
        CRYPTO.DEFAULT_ITERATIONS,
        salt,
        base_nonce,
        4096,
        len(meta_bytes),
    )
    header = fixed + meta_bytes
    key = CRYPTO._derive_key(CRYPTO._read_passphrase_file(pf), salt, CRYPTO.DEFAULT_ITERATIONS)
    aead = CRYPTO.AESGCM(key)
    ct0 = aead.encrypt(
        CRYPTO._chunk_nonce(base_nonce, 0),
        b"",
        CRYPTO._chunk_aad(header, 0, CRYPTO.FLAG_CONTINUATION),
    )
    ct1 = aead.encrypt(
        CRYPTO._chunk_nonce(base_nonce, 1),
        b"end",
        CRYPTO._chunk_aad(header, 1, CRYPTO.FLAG_FINAL),
    )
    bad_stream = _reassemble(
        header,
        [(CRYPTO.FLAG_CONTINUATION, len(ct0), ct0), (CRYPTO.FLAG_FINAL, len(ct1), ct1)],
    )
    p = tmp_path / "empty_cont.enc"
    p.write_bytes(bad_stream)
    with pytest.raises(CRYPTO.BackupCryptoError, match="Empty non-final chunk"):
        CRYPTO.verify_file(p, passphrase_file=pf)

    # Conservative per-key AES-GCM plaintext ceiling enforced on both encrypt and decrypt.
    src = tmp_path / "over_limit.bin"
    src.write_bytes(b"A" * 5000)
    enc = tmp_path / "over_limit.enc"
    with pytest.raises(CRYPTO.BackupCryptoError, match="per-key AES-GCM safety limit"):
        CRYPTO.encrypt_file(
            src,
            enc,
            passphrase_file=pf,
            project="bytemoot-staging",
            chunk_size=4096,
            max_plaintext_bytes=4096,
        )
    CRYPTO.encrypt_file(src, enc, passphrase_file=pf, project="bytemoot-staging", chunk_size=4096)
    with pytest.raises(CRYPTO.BackupCryptoError, match="per-key plaintext limit"):
        CRYPTO.verify_file(enc, passphrase_file=pf, max_plaintext_bytes=4096)


def test_bmenc1_wal_binding_future_timestamp_historical_restore_and_cli_exit_codes(tmp_path):
    pf = _passphrase_file(tmp_path)
    src = tmp_path / "000000010000000000000005"
    src.write_bytes(b"WAL-SEGMENT-PAYLOAD")
    enc = tmp_path / "wal.enc"

    # backup_kind='wal' requires wal_name.
    with pytest.raises(CRYPTO.BackupCryptoError, match="wal_name is required"):
        CRYPTO.encrypt_file(
            src, enc, passphrase_file=pf, project="bytemoot-prod", backup_kind="wal"
        )

    CRYPTO.encrypt_file(
        src,
        enc,
        passphrase_file=pf,
        project="bytemoot-prod",
        backup_kind="wal",
        wal_name="000000010000000000000005",
    )
    with pytest.raises(CRYPTO.AuthenticationError, match="WAL segment name mismatch"):
        CRYPTO.verify_file(
            enc,
            passphrase_file=pf,
            expect_project="bytemoot-prod",
            expect_kind="wal",
            expect_wal_name="000000010000000000000006",
        )
    ok = CRYPTO.verify_file(
        enc,
        passphrase_file=pf,
        expect_project="bytemoot-prod",
        expect_kind="wal",
        expect_wal_name="000000010000000000000005",
    )
    assert ok["metadata"]["wal_name"] == "000000010000000000000005"

    # Future timestamps (> +5 min) MUST be rejected even without max_age_hours or with historical.
    future_ts = (datetime.now(UTC) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future_enc = tmp_path / "future.enc"
    CRYPTO.encrypt_file(
        src,
        future_enc,
        passphrase_file=pf,
        project="bytemoot-prod",
        created_at_utc=future_ts,
    )
    with pytest.raises(CRYPTO.AuthenticationError, match="suspiciously in the future"):
        CRYPTO.verify_file(future_enc, passphrase_file=pf)
    with pytest.raises(CRYPTO.AuthenticationError, match="suspiciously in the future"):
        CRYPTO.verify_file(future_enc, passphrase_file=pf, historical_restore=True)

    # Historical restore allows expired legitimate archive while still enforcing project & AEAD.
    old_ts = (datetime.now(UTC) - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_enc = tmp_path / "old.enc"
    CRYPTO.encrypt_file(
        src,
        old_enc,
        passphrase_file=pf,
        project="bytemoot-prod",
        created_at_utc=old_ts,
    )
    with pytest.raises(CRYPTO.AuthenticationError, match="exceeds max age"):
        CRYPTO.verify_file(
            old_enc, passphrase_file=pf, expect_project="bytemoot-prod", max_age_hours=24
        )
    verified = CRYPTO.verify_file(
        old_enc,
        passphrase_file=pf,
        expect_project="bytemoot-prod",
        max_age_hours=24,
        historical_restore=True,
    )
    assert verified["metadata"]["project"] == "bytemoot-prod"
    with pytest.raises(CRYPTO.AuthenticationError, match="project mismatch"):
        CRYPTO.verify_file(
            old_enc,
            passphrase_file=pf,
            expect_project="bytemoot-staging",
            historical_restore=True,
        )

    # CLI exit codes: 0 on success, 2 on failure.
    cli_enc = tmp_path / "cli.enc"
    cli_dec = tmp_path / "cli.dec"
    assert (
        CRYPTO.main(
            [
                "encrypt",
                "--input",
                str(src),
                "--output",
                str(cli_enc),
                "--passphrase-file",
                str(pf),
                "--project",
                "bytemoot-prod",
            ]
        )
        == 0
    )
    assert (
        CRYPTO.main(
            [
                "verify",
                "--input",
                str(cli_enc),
                "--passphrase-file",
                str(pf),
                "--expect-project",
                "bytemoot-prod",
            ]
        )
        == 0
    )
    assert (
        CRYPTO.main(
            [
                "decrypt",
                "--input",
                str(cli_enc),
                "--output",
                str(cli_dec),
                "--passphrase-file",
                str(pf),
                "--expect-project",
                "wrong-project",
            ]
        )
        == 2
    )
    assert not cli_dec.exists()


def test_bmenc1_rejects_legacy_cbc_without_automatic_downgrade(tmp_path):
    pf = _passphrase_file(tmp_path)
    legacy = tmp_path / "legacy-cbc.tar.gz.enc"
    legacy.write_bytes(b"Salted__" + os.urandom(64))
    dec = tmp_path / "legacy.dec"
    with pytest.raises(CRYPTO.LegacyFormatError, match="Automatic downgrade is strictly forbidden"):
        CRYPTO.decrypt_file(legacy, dec, passphrase_file=pf)
    assert not dec.exists()


def test_bmenc1_rejects_forged_ciphertext_with_matching_sha256_and_stale_replay(tmp_path):
    pf_legit = _passphrase_file(tmp_path, "legit.pass", "legitimate-offline-backup-key-2026")
    pf_attacker = _passphrase_file(tmp_path, "attacker.pass", "attacker-chosen-passphrase-2026!!")

    # Attacker creates a syntactically valid BMENC1 file + matching .sha256 with attacker key.
    forged_plain = tmp_path / "forged.tar.gz"
    forged_plain.write_bytes(b"malicious-db-dump")
    forged_enc = tmp_path / "backup.tar.gz.enc"
    CRYPTO.encrypt_file(
        forged_plain, forged_enc, passphrase_file=pf_attacker, project="bytemoot-prod"
    )
    forged_sha = hashlib.sha256(forged_enc.read_bytes()).hexdigest()
    (tmp_path / "backup.tar.gz.enc.sha256").write_text(
        f"{forged_sha}  backup.tar.gz.enc\n", encoding="utf-8"
    )
    # Transport SHA-256 matches, yet AEAD decryption with legit offline key MUST fail!
    assert hashlib.sha256(forged_enc.read_bytes()).hexdigest() == forged_sha
    with pytest.raises(CRYPTO.AuthenticationError):
        CRYPTO.decrypt_file(
            forged_enc,
            tmp_path / "out.tar.gz",
            passphrase_file=pf_legit,
            expect_project="bytemoot-prod",
        )
    assert not (tmp_path / "out.tar.gz").exists()

    # Stale legitimate backup replay & cross-project backup replay MUST be rejected when checked.
    old_ts = (datetime.now(UTC) - timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_enc = tmp_path / "old-legit.enc"
    info = CRYPTO.encrypt_file(
        forged_plain,
        old_enc,
        passphrase_file=pf_legit,
        project="bytemoot-staging",
        backup_kind="full",
        created_at_utc=old_ts,
    )
    with pytest.raises(CRYPTO.AuthenticationError, match="exceeds max age"):
        CRYPTO.verify_file(old_enc, passphrase_file=pf_legit, max_age_hours=24.0)
    with pytest.raises(CRYPTO.AuthenticationError, match="project mismatch"):
        CRYPTO.verify_file(old_enc, passphrase_file=pf_legit, expect_project="bytemoot-prod")
    with pytest.raises(CRYPTO.AuthenticationError, match="Backup ID mismatch"):
        CRYPTO.verify_file(
            old_enc,
            passphrase_file=pf_legit,
            expect_backup_id="00000000-0000-0000-0000-000000000000",
        )
    verified = CRYPTO.verify_file(
        old_enc,
        passphrase_file=pf_legit,
        expect_project="bytemoot-staging",
        expect_backup_id=info["metadata"]["backup_id"],
    )
    assert verified["plaintext_bytes"] == len(b"malicious-db-dump")


def test_bmenc1_cleanup_on_disk_full_and_interrupt(tmp_path):
    pf = _passphrase_file(tmp_path)
    src = tmp_path / "big.bin"
    src.write_bytes(os.urandom(4096 * 4))
    enc = tmp_path / "big.enc"
    CRYPTO.encrypt_file(src, enc, passphrase_file=pf, project="bytemoot-staging", chunk_size=4096)

    dec_enospc = tmp_path / "enospc.dec"
    real_fdopen = os.fdopen

    class FailingWriter:
        def __init__(self, inner):
            self._inner = inner
            self._calls = 0

        def write(self, data):
            self._calls += 1
            if self._calls >= 2:
                raise OSError(errno.ENOSPC, "No space left on device")
            return self._inner.write(data)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def _enospc_fdopen(fd, mode="wb"):
        return FailingWriter(real_fdopen(fd, mode))

    with (
        patch.object(os, "fdopen", side_effect=_enospc_fdopen),
        pytest.raises(OSError, match="No space left on device"),
    ):
        CRYPTO.decrypt_file(enc, dec_enospc, passphrase_file=pf)
    assert not dec_enospc.exists()
    assert not list(tmp_path.glob(".enospc.dec.tmp.*"))

    # Simulated SIGINT / KeyboardInterrupt mid-decrypt must also leave zero partial plaintext.
    dec_int = tmp_path / "interrupted.dec"

    class InterruptWriter:
        def __init__(self, inner):
            self._inner = inner

        def write(self, data):
            raise KeyboardInterrupt("simulated SIGINT")

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def _interrupt_fdopen(fd, mode="wb"):
        return InterruptWriter(real_fdopen(fd, mode))

    with (
        patch.object(os, "fdopen", side_effect=_interrupt_fdopen),
        pytest.raises(KeyboardInterrupt),
    ):
        CRYPTO.decrypt_file(enc, dec_int, passphrase_file=pf)
    assert not dec_int.exists()
    assert not list(tmp_path.glob(".interrupted.dec.tmp.*"))


def test_safe_extract_tar_rejects_traversal_symlinks_hardlinks_before_extracting(tmp_path):
    def _make_tar(name: str, builder) -> Path:
        p = tmp_path / name
        with tarfile.open(p, "w:gz") as tf:
            builder(tf)
        return p

    # 1. Path traversal with earlier valid file -> MUST extract ZERO files.
    def build_traversal(tf: tarfile.TarFile):
        good = tarfile.TarInfo("good.txt")
        good.size = 2
        tf.addfile(good, io.BytesIO(b"ok"))
        evil = tarfile.TarInfo("../escape.txt")
        evil.size = 4
        tf.addfile(evil, io.BytesIO(b"evil"))

    dest1 = tmp_path / "out_trav"
    with pytest.raises(CRYPTO.BackupCryptoError, match="traversal"):
        CRYPTO.safe_extract_tar(_make_tar("trav.tar.gz", build_traversal), dest1)
    assert not (dest1 / "good.txt").exists()
    assert not (tmp_path / "escape.txt").exists()

    # 2. Symlink rejected before extraction.
    def build_symlink(tf: tarfile.TarFile):
        sym = tarfile.TarInfo("link")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "/etc/passwd"
        tf.addfile(sym)

    with pytest.raises(CRYPTO.BackupCryptoError, match="symlink"):
        CRYPTO.safe_extract_tar(_make_tar("sym.tar.gz", build_symlink), tmp_path / "out_sym")

    # 3. Hardlink rejected before extraction.
    def build_hardlink(tf: tarfile.TarFile):
        lnk = tarfile.TarInfo("hard")
        lnk.type = tarfile.LNKTYPE
        lnk.linkname = "good.txt"
        tf.addfile(lnk)

    with pytest.raises(CRYPTO.BackupCryptoError, match="symlink/hardlink"):
        CRYPTO.safe_extract_tar(_make_tar("lnk.tar.gz", build_hardlink), tmp_path / "out_lnk")

    # 4. Clean bundle extracts properly.
    def build_clean(tf: tarfile.TarFile):
        info = tarfile.TarInfo("database.dump")
        info.size = 5
        tf.addfile(info, io.BytesIO(b"PGDMP"))

    dest_ok = tmp_path / "out_ok"
    files = CRYPTO.safe_extract_tar(_make_tar("ok.tar.gz", build_clean), dest_ok)
    assert files == ["database.dump"]
    assert (dest_ok / "database.dump").read_bytes() == b"PGDMP"

    # 5. Special file (FIFO), NUL byte, Windows drive prefix, max_members & max_total_bytes.
    def build_fifo(tf: tarfile.TarFile):
        fifo = tarfile.TarInfo("pipe")
        fifo.type = tarfile.FIFOTYPE
        tf.addfile(fifo)

    with pytest.raises(CRYPTO.BackupCryptoError, match="special file"):
        CRYPTO.safe_extract_tar(_make_tar("fifo.tar.gz", build_fifo), tmp_path / "out_fifo")

    with pytest.raises(CRYPTO.BackupCryptoError, match="NUL byte"):
        CRYPTO._validate_tar_member_name("good\x00evil.txt")

    def build_drive(tf: tarfile.TarFile):
        bad = tarfile.TarInfo("C:/escape.txt")
        bad.size = 2
        tf.addfile(bad, io.BytesIO(b"no"))

    with pytest.raises(CRYPTO.BackupCryptoError, match="absolute/drive path"):
        CRYPTO.safe_extract_tar(_make_tar("drive.tar.gz", build_drive), tmp_path / "out_drive")

    def build_two_files(tf: tarfile.TarFile):
        for name in ("a.txt", "b.txt"):
            info = tarfile.TarInfo(name)
            info.size = 10
            tf.addfile(info, io.BytesIO(b"0123456789"))

    two_tar = _make_tar("two.tar.gz", build_two_files)
    with pytest.raises(CRYPTO.BackupCryptoError, match="member count"):
        CRYPTO.safe_extract_tar(two_tar, tmp_path / "out_max_m", max_members=1)
    assert not (tmp_path / "out_max_m" / "a.txt").exists()

    with pytest.raises(CRYPTO.BackupCryptoError, match="expanded size exceeds limit"):
        CRYPTO.safe_extract_tar(two_tar, tmp_path / "out_max_b", max_total_bytes=15)
    assert not (tmp_path / "out_max_b" / "a.txt").exists()


def test_bmenc1_streaming_memory_ceiling_and_throughput(tmp_path):
    """Verify O(1) streaming heap memory; set BYTEMOOT_LARGE_CRYPTO_TEST=1 for full 1 GiB test."""
    pf = _passphrase_file(tmp_path)
    large = os.environ.get("BYTEMOOT_LARGE_CRYPTO_TEST") == "1"
    total_bytes = 1024 * 1024 * 1024 if large else 16 * 1024 * 1024
    src = tmp_path / "stream.bin"
    block = os.urandom(1024 * 1024)
    expected_sha = hashlib.sha256()
    with src.open("wb") as fh:
        for _ in range(total_bytes // len(block)):
            fh.write(block)
            expected_sha.update(block)

    enc = tmp_path / "stream.enc"
    dec = tmp_path / "stream.dec"

    tracemalloc.start()
    t0 = time.monotonic()
    info = CRYPTO.encrypt_file(src, enc, passphrase_file=pf, project="bytemoot-drill")
    t1 = time.monotonic()
    CRYPTO.decrypt_file(enc, dec, passphrase_file=pf, expect_project="bytemoot-drill")
    t2 = time.monotonic()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    actual_sha = hashlib.sha256()
    with dec.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            actual_sha.update(chunk)
    assert actual_sha.hexdigest() == expected_sha.hexdigest()
    assert info["chunks"] == total_bytes // CRYPTO.DEFAULT_CHUNK_SIZE
    # Streaming peak Python heap must stay strictly bounded (< 32 MiB even for 1 GiB file!).
    assert peak < 32 * 1024 * 1024, f"Streaming heap peak too high: {peak / (1024 * 1024):.2f} MiB"
    mib = total_bytes / (1024 * 1024)
    print(
        f"\nBMENC1 streaming {int(mib)} MiB: "
        f"enc={t1 - t0:.2f}s ({mib / max(t1 - t0, 1e-6):.1f} MiB/s), "
        f"dec={t2 - t1:.2f}s ({mib / max(t2 - t1, 1e-6):.1f} MiB/s), "
        f"peak_heap={peak / (1024 * 1024):.2f} MiB"
    )
