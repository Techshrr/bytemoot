#!/usr/bin/env python3
"""Continuous BMENC1 AEAD WAL archiver daemon for ByteMoot production PITR (F-01).

Architecture:
- PostgreSQL runs with ``wal_level=replica``, ``archive_mode=on``, and
  ``archive_timeout=180`` (leaving <=120s encryption + upload + retry margin to
  meet the <=300s RPO budget even on low-traffic sites).
- PostgreSQL's ``archive_command`` atomically copies each closed WAL segment into
  ``<spool_dir>/pending/<wal_name>`` after checking disk free headroom.
- This daemon continuously scans ``pending/``, encrypts each segment with BMENC1
  AES-256-GCM (binding ``backup_kind="wal"`` and ``wal_name`` in authenticated
  header metadata), uploads it + its transport ``.sha256`` to off-site S3/R2,
  and deletes the local spool copy ONLY after verified R2 persistence.
- Survives restarts idempotently (reuses an already-encrypted valid BMENC1 copy
  in ``encrypted/`` if interrupted mid-upload) and uses exponential backoff
  during temporary R2 outages without dropping WAL segments.
- Atomically publishes Prometheus textfile metrics to ``--metrics-file``.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

WAL_SEGMENT_RE = re.compile(
    r"^[0-9A-Fa-f]{24}(\.[0-9A-Fa-f]{8}\.backup)?$|^000000[0-9A-Fa-f]{2}\.history$"
)


def _load_sibling(module_name: str, filename: str):
    script_path = Path(__file__).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load sibling module {script_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _disk_free_percent(path: Path) -> float:
    usage = shutil.disk_usage(path)
    if usage.total <= 0:
        return 0.0
    return (usage.free / usage.total) * 100.0


def write_metrics_atomically(metrics_file: Path | None, metrics: dict[str, float | int]) -> None:
    if metrics_file is None:
        return
    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        (
            "# HELP bytemoot_wal_archive_last_success_timestamp_seconds "
            "Unix timestamp of last verified R2 WAL upload."
        ),
        "# TYPE bytemoot_wal_archive_last_success_timestamp_seconds gauge",
        f"bytemoot_wal_archive_last_success_timestamp_seconds {metrics['last_success_ts']:.3f}",
        (
            "# HELP bytemoot_wal_archive_pending_segments "
            "Number of WAL segments waiting in local spool."
        ),
        "# TYPE bytemoot_wal_archive_pending_segments gauge",
        f"bytemoot_wal_archive_pending_segments {int(metrics['pending_segments'])}",
        "# HELP bytemoot_wal_archive_consecutive_failures Consecutive WAL archive/upload failures.",
        "# TYPE bytemoot_wal_archive_consecutive_failures gauge",
        f"bytemoot_wal_archive_consecutive_failures {int(metrics['consecutive_failures'])}",
        (
            "# HELP bytemoot_wal_archive_spool_free_percent "
            "Free disk percentage on WAL spool filesystem."
        ),
        "# TYPE bytemoot_wal_archive_spool_free_percent gauge",
        f"bytemoot_wal_archive_spool_free_percent {metrics['spool_free_percent']:.2f}",
        (
            "# HELP bytemoot_wal_archive_last_duration_seconds "
            "Duration of the last WAL encrypt+upload cycle."
        ),
        "# TYPE bytemoot_wal_archive_last_duration_seconds gauge",
        f"bytemoot_wal_archive_last_duration_seconds {metrics['last_duration_seconds']:.3f}",
        (
            "# HELP bytemoot_wal_archive_uploaded_total "
            "Total WAL segments encrypted and uploaded in this process."
        ),
        "# TYPE bytemoot_wal_archive_uploaded_total counter",
        f"bytemoot_wal_archive_uploaded_total {int(metrics['uploaded_total'])}",
        "",
    ]
    fd, tmp_name = tempfile.mkstemp(prefix=".wal-metrics.", dir=str(metrics_file.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
            fh.flush()
            os.fsync(fh.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, metrics_file)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


class WalArchiver:
    def __init__(
        self,
        *,
        spool_dir: Path,
        passphrase_file: Path,
        project: str,
        endpoint_url: str,
        bucket: str,
        prefix: str,
        metrics_file: Path | None = None,
        min_free_percent: float = 10.0,
        crypto_module: Any = None,
        offsite_module: Any = None,
    ) -> None:
        self.spool_dir = spool_dir
        self.pending_dir = spool_dir / "pending"
        self.encrypted_dir = spool_dir / "encrypted"
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        self.encrypted_dir.mkdir(parents=True, exist_ok=True)
        self.passphrase_file = passphrase_file
        self.project = project
        self.endpoint_url = endpoint_url
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.metrics_file = metrics_file
        self.min_free_percent = min_free_percent
        self.crypto = crypto_module or _load_sibling("backup_crypto", "backup-crypto.py")
        self.offsite = offsite_module or _load_sibling("offsite_backup", "offsite-backup.py")

        self.last_success_ts: float = 0.0
        self.consecutive_failures: int = 0
        self.last_duration_seconds: float = 0.0
        self.uploaded_total: int = 0

    def _pending_segments(self) -> list[Path]:
        items: list[Path] = []
        for entry in sorted(self.pending_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_file() or entry.name.startswith("."):
                continue
            if not WAL_SEGMENT_RE.match(entry.name):
                continue
            items.append(entry)
        return items

    def _encrypted_orphans(self) -> list[Path]:
        """Encrypted segments left behind after a crash between encrypt and upload."""
        pending_names = {p.name for p in self._pending_segments()}
        orphans: list[Path] = []
        for entry in sorted(self.encrypted_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_file() or not entry.name.endswith(".enc") or entry.name.startswith("."):
                continue
            wal_name = entry.name[:-4]
            if wal_name not in pending_names and WAL_SEGMENT_RE.match(wal_name):
                orphans.append(entry)
        return orphans

    def _publish_metrics(self, *, now_ts: float | None = None) -> dict[str, float | int]:
        pending_count = len(self._pending_segments()) + len(self._encrypted_orphans())
        free_pct = _disk_free_percent(self.spool_dir)
        snapshot = {
            "last_success_ts": self.last_success_ts,
            "pending_segments": pending_count,
            "consecutive_failures": self.consecutive_failures,
            "spool_free_percent": free_pct,
            "last_duration_seconds": self.last_duration_seconds,
            "uploaded_total": self.uploaded_total,
        }
        write_metrics_atomically(self.metrics_file, snapshot)
        return snapshot

    def _ensure_encrypted(self, pending_path: Path) -> Path:
        wal_name = pending_path.name
        enc_path = self.encrypted_dir / f"{wal_name}.enc"
        if enc_path.is_file():
            try:
                self.crypto.verify_file(
                    enc_path,
                    passphrase_file=self.passphrase_file,
                    expect_project=self.project,
                    expect_kind="wal",
                    expect_wal_name=wal_name,
                    historical_restore=True,
                )
                return enc_path
            except Exception:
                enc_path.unlink(missing_ok=True)
        free_pct = _disk_free_percent(self.spool_dir)
        if free_pct < self.min_free_percent:
            raise RuntimeError(
                f"WAL spool free disk {free_pct:.2f}% is below safety floor "
                f"{self.min_free_percent:.2f}%; refusing to allocate new encrypted temp file."
            )
        self.crypto.encrypt_file(
            pending_path,
            enc_path,
            passphrase_file=self.passphrase_file,
            project=self.project,
            backup_kind="wal",
            wal_name=wal_name,
        )
        return enc_path

    def process_once(self) -> dict[str, Any]:
        """Process all currently pending/orphaned WAL segments once."""
        processed = 0
        failed = 0

        # First finish uploading any encrypted segments left over after a restart.
        for enc_path in self._encrypted_orphans():
            wal_name = enc_path.name[:-4]
            started = time.monotonic()
            try:
                remote_key = f"{self.prefix}/{wal_name}.enc" if self.prefix else f"{wal_name}.enc"
                self.offsite.upload(self.endpoint_url, self.bucket, remote_key, enc_path)
                enc_path.unlink(missing_ok=True)
                self.last_duration_seconds = time.monotonic() - started
                self.last_success_ts = time.time()
                self.consecutive_failures = 0
                self.uploaded_total += 1
                processed += 1
            except (Exception, SystemExit) as exc:
                self.consecutive_failures += 1
                failed += 1
                print(
                    f"ERROR: failed to upload orphaned encrypted WAL {wal_name}: {exc}",
                    file=sys.stderr,
                )
                break

        if failed == 0:
            for pending_path in self._pending_segments():
                wal_name = pending_path.name
                started = time.monotonic()
                try:
                    enc_path = self._ensure_encrypted(pending_path)
                    remote_key = (
                        f"{self.prefix}/{wal_name}.enc" if self.prefix else f"{wal_name}.enc"
                    )
                    self.offsite.upload(self.endpoint_url, self.bucket, remote_key, enc_path)
                    pending_path.unlink(missing_ok=True)
                    enc_path.unlink(missing_ok=True)
                    self.last_duration_seconds = time.monotonic() - started
                    self.last_success_ts = time.time()
                    self.consecutive_failures = 0
                    self.uploaded_total += 1
                    processed += 1
                except (Exception, SystemExit) as exc:
                    self.consecutive_failures += 1
                    failed += 1
                    print(
                        f"ERROR: failed to archive WAL {wal_name}: {exc}",
                        file=sys.stderr,
                    )
                    break

        metrics = self._publish_metrics()
        return {"processed": processed, "failed": failed, "metrics": metrics}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--spool-dir",
        type=Path,
        default=Path(os.environ.get("BYTEMOOT_WAL_SPOOL_DIR", "/var/lib/bytemoot-wal-spool")),
    )
    parser.add_argument(
        "--passphrase-file",
        type=Path,
        default=Path(
            os.environ.get("BYTEMOOT_BACKUP_PASSPHRASE_FILE", "/run/secrets/backup_passphrase")
        ),
    )
    parser.add_argument(
        "--project",
        default=os.environ.get("COMPOSE_PROJECT_NAME", "bytemoot-prod"),
    )
    parser.add_argument(
        "--endpoint-url",
        default=os.environ.get("BACKUP_S3_ENDPOINT_URL", ""),
    )
    parser.add_argument(
        "--bucket",
        default=os.environ.get("BACKUP_S3_BUCKET", ""),
    )
    parser.add_argument(
        "--prefix",
        default=os.environ.get("BACKUP_WAL_PREFIX", ""),
    )
    parser.add_argument(
        "--metrics-file",
        type=Path,
        default=Path(
            os.environ.get(
                "BYTEMOOT_WAL_METRICS_FILE",
                "/var/lib/bytemoot-metrics/bytemoot-wal-archive.prom",
            )
        ),
    )
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=float(os.environ.get("BYTEMOOT_WAL_POLL_SECONDS", "5")),
    )
    parser.add_argument(
        "--min-free-percent",
        type=float,
        default=float(os.environ.get("BYTEMOOT_WAL_MIN_FREE_PERCENT", "10")),
    )
    parser.add_argument("--once", action="store_true", default=False)
    args = parser.parse_args(argv)

    if not args.endpoint_url or not args.bucket:
        print("ERROR: --endpoint-url and --bucket (or BACKUP_S3_*) are required.", file=sys.stderr)
        return 2

    prefix = args.prefix or f"{args.project}/wal"
    archiver = WalArchiver(
        spool_dir=args.spool_dir,
        passphrase_file=args.passphrase_file,
        project=args.project,
        endpoint_url=args.endpoint_url,
        bucket=args.bucket,
        prefix=prefix,
        metrics_file=args.metrics_file,
        min_free_percent=args.min_free_percent,
    )

    if args.once:
        result = archiver.process_once()
        return 0 if result["failed"] == 0 else 1

    stop = False

    def _stop(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    while not stop:
        result = archiver.process_once()
        if result["failed"] > 0:
            exp_backoff = 5.0 * (2 ** min(archiver.consecutive_failures - 1, 4))
            sleep_for = min(60.0, max(args.poll_seconds, exp_backoff))
        else:
            sleep_for = args.poll_seconds
        deadline = time.monotonic() + sleep_for
        while not stop and time.monotonic() < deadline:
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
