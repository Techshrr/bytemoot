"""Unit tests for production continuous BMENC1 WAL archiver daemon (F-01)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


DAEMON = _load_module("wal_archiver_daemon", "deploy/wal-archiver-daemon.py")
CRYPTO = _load_module("backup_crypto", "deploy/backup-crypto.py")


class FakeOffsite:
    def __init__(self, *, fail_times: int = 0):
        self.fail_times = fail_times
        self.uploaded: dict[str, bytes] = {}
        self.calls = 0

    def upload(self, endpoint_url: str, bucket: str, key: str, local_path: Path) -> None:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("simulated R2 transient outage")
        self.uploaded[key] = local_path.read_bytes()


def test_wal_archiver_encrypts_binds_wal_name_uploads_and_emits_metrics(tmp_path):
    spool = tmp_path / "spool"
    pending = spool / "pending"
    pending.mkdir(parents=True)
    seg_name = "00000001000000000000000A"
    (pending / seg_name).write_bytes(b"WAL-BYTES-" * 200)
    # Non-WAL stray files must be ignored.
    (pending / ".tmp-writing").write_bytes(b"ignore")

    pf = tmp_path / "backup_passphrase"
    pf.write_text("pitr-wal-archiver-passphrase-2026\n", encoding="utf-8")
    metrics_file = tmp_path / "metrics" / "bytemoot-wal-archive.prom"
    fake_offsite = FakeOffsite()

    archiver = DAEMON.WalArchiver(
        spool_dir=spool,
        passphrase_file=pf,
        project="bytemoot-prod",
        endpoint_url="https://example.r2.cloudflarestorage.com",
        bucket="bytemoot-backups",
        prefix="bytemoot-prod/wal",
        metrics_file=metrics_file,
        crypto_module=CRYPTO,
        offsite_module=fake_offsite,
    )
    res = archiver.process_once()
    assert res["processed"] == 1
    assert res["failed"] == 0
    assert not (pending / seg_name).exists()
    assert not (spool / "encrypted" / f"{seg_name}.enc").exists()

    remote_key = f"bytemoot-prod/wal/{seg_name}.enc"
    assert remote_key in fake_offsite.uploaded
    # Verify uploaded bytes are authentic BMENC1 bound to wal_name & project.
    downloaded = tmp_path / "downloaded.enc"
    downloaded.write_bytes(fake_offsite.uploaded[remote_key])
    verified = CRYPTO.verify_file(
        downloaded,
        passphrase_file=pf,
        expect_project="bytemoot-prod",
        expect_kind="wal",
        expect_wal_name=seg_name,
    )
    assert verified["metadata"]["wal_name"] == seg_name
    assert verified["plaintext_bytes"] == len(b"WAL-BYTES-" * 200)

    prom_text = metrics_file.read_text(encoding="utf-8")
    assert "bytemoot_wal_archive_pending_segments 0" in prom_text
    assert "bytemoot_wal_archive_consecutive_failures 0" in prom_text
    assert "bytemoot_wal_archive_uploaded_total 1" in prom_text


def test_wal_archiver_retains_wal_on_r2_outage_and_recovers_after_restart(tmp_path):
    spool = tmp_path / "spool"
    pending = spool / "pending"
    pending.mkdir(parents=True)
    seg_name = "00000001000000000000000B"
    (pending / seg_name).write_bytes(b"WAL-SEGMENT-B")

    pf = tmp_path / "backup_passphrase"
    pf.write_text("pitr-wal-archiver-passphrase-2026\n", encoding="utf-8")
    metrics_file = tmp_path / "bytemoot-wal-archive.prom"

    # First attempt fails during R2 upload; plaintext & encrypted files MUST survive locally.
    flaky_offsite = FakeOffsite(fail_times=1)
    archiver1 = DAEMON.WalArchiver(
        spool_dir=spool,
        passphrase_file=pf,
        project="bytemoot-prod",
        endpoint_url="https://example.r2.cloudflarestorage.com",
        bucket="bytemoot-backups",
        prefix="bytemoot-prod/wal",
        metrics_file=metrics_file,
        crypto_module=CRYPTO,
        offsite_module=flaky_offsite,
    )
    r1 = archiver1.process_once()
    assert r1["failed"] == 1
    assert archiver1.consecutive_failures == 1
    assert (pending / seg_name).exists()
    assert (spool / "encrypted" / f"{seg_name}.enc").exists()

    # Simulate restart with a fresh WalArchiver instance after R2 recovers.
    archiver2 = DAEMON.WalArchiver(
        spool_dir=spool,
        passphrase_file=pf,
        project="bytemoot-prod",
        endpoint_url="https://example.r2.cloudflarestorage.com",
        bucket="bytemoot-backups",
        prefix="bytemoot-prod/wal",
        metrics_file=metrics_file,
        crypto_module=CRYPTO,
        offsite_module=flaky_offsite,
    )
    r2 = archiver2.process_once()
    assert r2["processed"] == 1
    assert r2["failed"] == 0
    assert archiver2.consecutive_failures == 0
    assert not (pending / seg_name).exists()
    assert f"bytemoot-prod/wal/{seg_name}.enc" in flaky_offsite.uploaded


def test_wal_archiver_enforces_spool_disk_watermark(tmp_path):
    spool = tmp_path / "spool"
    pending = spool / "pending"
    pending.mkdir(parents=True)
    seg_name = "00000001000000000000000C"
    (pending / seg_name).write_bytes(b"WAL-SEGMENT-C")

    pf = tmp_path / "backup_passphrase"
    pf.write_text("pitr-wal-archiver-passphrase-2026\n", encoding="utf-8")
    fake_offsite = FakeOffsite()
    archiver = DAEMON.WalArchiver(
        spool_dir=spool,
        passphrase_file=pf,
        project="bytemoot-prod",
        endpoint_url="https://example.r2.cloudflarestorage.com",
        bucket="bytemoot-backups",
        prefix="bytemoot-prod/wal",
        min_free_percent=10.0,
        crypto_module=CRYPTO,
        offsite_module=fake_offsite,
    )
    with patch.object(DAEMON, "_disk_free_percent", return_value=4.5):
        res = archiver.process_once()
    assert res["failed"] == 1
    assert (pending / seg_name).exists()
    assert not fake_offsite.uploaded
