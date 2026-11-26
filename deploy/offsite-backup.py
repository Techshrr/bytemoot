#!/usr/bin/env python3
"""Upload or download BMENC1 AEAD-encrypted ByteMoot backups to/from S3/R2 off-site storage.

Uses boto3 already locked in ByteMoot's Python environment (no extra dependencies).
Credentials are read exclusively from secret files or environment variables, never CLI args.

Security boundary:
- Transport SHA-256 (.sha256 & S3 metadata) detects accidental transfer corruption ONLY.
- Cryptographic authenticity & tamper resistance are enforced exclusively by BMENC1
  AES-256-GCM AEAD verification/decryption (deploy/backup-crypto.py) with the offline passphrase.
- Refuses to upload legacy unauthenticated OpenSSL CBC ('Salted__') or non-BMENC1 .enc archives.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
from pathlib import Path
from urllib.parse import urlsplit

import boto3
from botocore.config import Config

BMENC1_MAGIC = b"BMENC1"
LEGACY_CBC_MAGIC = b"Salted__"
FIXED_HEADER_STRUCT = struct.Struct(">6sBBI16s12sIH")


def _read_secret(env_name: str) -> str:
    file_path = os.environ.get(f"{env_name}_FILE", "").strip()
    raw = os.environ.get(env_name, "").strip()
    if file_path and raw:
        raise SystemExit(f"Set only {env_name} or {env_name}_FILE.")
    if file_path:
        value = Path(file_path).read_text(encoding="utf-8").strip()
    else:
        value = raw
    if not value:
        raise SystemExit(f"{env_name} or {env_name}_FILE is required.")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inspect_bmenc1_header(path: Path) -> dict[str, str]:
    with path.open("rb") as handle:
        fixed = handle.read(FIXED_HEADER_STRUCT.size)
        if fixed.startswith(LEGACY_CBC_MAGIC):
            raise SystemExit(
                "REFUSED: legacy unauthenticated OpenSSL CBC ('Salted__') archive; "
                "re-encrypt with BMENC1 AES-256-GCM before uploading."
            )
        if len(fixed) != FIXED_HEADER_STRUCT.size or not fixed.startswith(BMENC1_MAGIC):
            raise SystemExit(
                f"REFUSED: {path.name} is not a BMENC1 AEAD-encrypted backup archive."
            )
        _, version, _, _, _, _, _, meta_len = FIXED_HEADER_STRUCT.unpack(fixed)
        if version != 1 or meta_len > 4096:
            raise SystemExit("REFUSED: invalid BMENC1 header version or metadata length.")
        meta_raw = handle.read(meta_len)
        meta = json.loads(meta_raw.decode("utf-8")) if meta_len else {}
    out: dict[str, str] = {"aead_format": "BMENC1"}
    for key in ("backup_id", "project", "backup_kind", "created_at_utc"):
        val = meta.get(key)
        if isinstance(val, str) and val:
            out[key] = val
    return out


def _client(endpoint_url: str):
    parsed = urlsplit(endpoint_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise SystemExit("BACKUP_S3_ENDPOINT_URL must be a valid HTTPS URL.")
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=os.environ.get("BACKUP_S3_REGION", "auto"),
        aws_access_key_id=_read_secret("BACKUP_S3_ACCESS_KEY_ID"),
        aws_secret_access_key=_read_secret("BACKUP_S3_SECRET_ACCESS_KEY"),
        config=Config(
            connect_timeout=5,
            read_timeout=30,
            retries={"mode": "standard", "total_max_attempts": 3},
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def upload(endpoint_url: str, bucket: str, key: str, local_path: Path) -> None:
    if not local_path.is_file():
        raise SystemExit(f"Backup file not found: {local_path}")
    header_meta = _inspect_bmenc1_header(local_path)
    expected = _sha256_file(local_path)
    metadata = {"sha256": expected, **header_meta}
    client = _client(endpoint_url)
    with local_path.open("rb") as handle:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=handle,
            ContentType="application/octet-stream",
            Metadata=metadata,
        )
    client.put_object(
        Bucket=bucket,
        Key=f"{key}.sha256",
        Body=f"{expected}  {local_path.name}\n".encode("utf-8"),
        ContentType="text/plain; charset=utf-8",
    )
    head = client.head_object(Bucket=bucket, Key=key)
    if head["ContentLength"] != local_path.stat().st_size:
        raise SystemExit("Uploaded object size mismatch.")
    if head.get("Metadata", {}).get("sha256") != expected:
        raise SystemExit("Uploaded object SHA-256 metadata mismatch.")
    if head.get("Metadata", {}).get("aead_format") != "BMENC1":
        raise SystemExit("Uploaded object AEAD format metadata mismatch.")
    print(
        f"Uploaded and verified BMENC1 object s3://{bucket}/{key} "
        f"({head['ContentLength']} bytes, sha256={expected}, "
        f"backup_id={header_meta.get('backup_id', 'unknown')})"
    )


def download(endpoint_url: str, bucket: str, key: str, local_path: Path) -> None:
    client = _client(endpoint_url)
    sha_obj = client.get_object(Bucket=bucket, Key=f"{key}.sha256")
    expected = sha_obj["Body"].read().decode("utf-8").strip().split()[0]
    if len(expected) != 64:
        raise SystemExit("Invalid remote .sha256 file.")
    local_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = local_path.with_suffix(local_path.suffix + ".partial")
    try:
        body = client.get_object(Bucket=bucket, Key=key)["Body"]
        with tmp_path.open("wb") as out:
            for chunk in iter(lambda: body.read(65536), b""):
                out.write(chunk)
        actual = _sha256_file(tmp_path)
        if actual != expected:
            raise SystemExit(f"Downloaded checksum mismatch: expected {expected}, got {actual}")
        _inspect_bmenc1_header(tmp_path)
        tmp_path.replace(local_path)
        if os.name != "nt":
            os.chmod(local_path, 0o600)
        local_path.with_name(local_path.name + ".sha256").write_text(
            f"{expected}  {local_path.name}\n", encoding="utf-8"
        )
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    print(
        f"Downloaded {local_path} (transport sha256={actual}; "
        "must pass BMENC1 AEAD decryption before restore)"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("upload", "download"):
        sp = sub.add_parser(name)
        sp.add_argument("--endpoint-url", default=os.environ.get("BACKUP_S3_ENDPOINT_URL", ""))
        sp.add_argument("--bucket", default=os.environ.get("BACKUP_S3_BUCKET", ""))
        sp.add_argument("--key", required=True)
        sp.add_argument("--file", required=True, type=Path)
    args = parser.parse_args(argv)
    if not args.endpoint_url or not args.bucket:
        raise SystemExit("--endpoint-url and --bucket (or BACKUP_S3_* env vars) are required.")
    if args.command == "upload":
        upload(args.endpoint_url, args.bucket, args.key, args.file)
    else:
        download(args.endpoint_url, args.bucket, args.key, args.file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
