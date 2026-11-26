#!/usr/bin/env python3
"""Upload or download verified encrypted ByteMoot backups to/from S3/R2 off-site storage.

Uses boto3 already locked in ByteMoot's Python environment (no extra dependencies).
Credentials are read exclusively from secret files or environment variables, never CLI args.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import boto3
from botocore.config import Config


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
    expected = _sha256_file(local_path)
    client = _client(endpoint_url)
    with local_path.open("rb") as handle:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=handle,
            ContentType="application/octet-stream",
            Metadata={"sha256": expected},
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
    print(
        f"Uploaded and verified s3://{bucket}/{key} "
        f"({head['ContentLength']} bytes, sha256={expected})"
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
        tmp_path.replace(local_path)
        local_path.with_name(local_path.name + ".sha256").write_text(
            f"{expected}  {local_path.name}\n", encoding="utf-8"
        )
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    print(f"Downloaded and verified {local_path} (sha256={actual})")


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
