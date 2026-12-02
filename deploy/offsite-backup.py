#!/usr/bin/env python3
"""Upload, download, list, and safely prune BMENC1 AEAD-encrypted ByteMoot backups on S3/R2.

Uses boto3 already locked in ByteMoot's Python environment (no extra dependencies).
Credentials are read exclusively from secret files or environment variables, never CLI args.

Security boundary:
- Transport SHA-256 (.sha256 & S3 metadata) detects accidental transfer corruption ONLY.
- Cryptographic authenticity & tamper resistance are enforced exclusively by BMENC1
  AES-256-GCM AEAD verification/decryption (deploy/backup-crypto.py) with the offline passphrase.
- Refuses to upload legacy unauthenticated OpenSSL CBC ('Salted__') or non-BMENC1 .enc archives.
- Uses multipart upload (boto3 TransferConfig) so archives >5 GiB succeed cleanly.
- Retention pruning enforces a hard floor of at least 2 retained valid .enc baselines and
  verifies the newest baseline via head_object before deleting any expired object.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config

BMENC1_MAGIC = b"BMENC1"
LEGACY_CBC_MAGIC = b"Salted__"
FIXED_HEADER_STRUCT = struct.Struct(">6sBBI16s12sIH")
MIN_RETAINED_BASELINES = 2
TRANSFER_CONFIG = TransferConfig(
    multipart_threshold=16 * 1024 * 1024,
    multipart_chunksize=16 * 1024 * 1024,
    max_concurrency=4,
    use_threads=True,
)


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
        if version != 1 or meta_len == 0 or meta_len > 4096:
            raise SystemExit("REFUSED: invalid BMENC1 header version or metadata length.")
        meta_raw = handle.read(meta_len)
        meta = json.loads(meta_raw.decode("utf-8"))
    out: dict[str, str] = {"aead_format": "BMENC1"}
    for key in ("backup_id", "project", "backup_kind", "created_at_utc", "wal_name"):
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
            connect_timeout=10,
            read_timeout=120,
            retries={"mode": "standard", "total_max_attempts": 4},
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
    extra_args = {
        "ContentType": "application/octet-stream",
        "Metadata": metadata,
    }
    if hasattr(client, "upload_file"):
        client.upload_file(
            Filename=str(local_path),
            Bucket=bucket,
            Key=key,
            ExtraArgs=extra_args,
            Config=TRANSFER_CONFIG,
        )
    else:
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
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{local_path.name}.partial.", dir=str(local_path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        body = client.get_object(Bucket=bucket, Key=key)["Body"]
        with os.fdopen(fd, "wb") as out:
            for chunk in iter(lambda: body.read(65536), b""):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        actual = _sha256_file(tmp_path)
        if actual != expected:
            raise SystemExit(f"Downloaded checksum mismatch: expected {expected}, got {actual}")
        _inspect_bmenc1_header(tmp_path)
        os.replace(tmp_path, local_path)
        if os.name != "nt":
            os.chmod(local_path, 0o600)
        sha_path = local_path.with_name(local_path.name + ".sha256")
        sha_path.write_text(f"{expected}  {local_path.name}\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(sha_path, 0o600)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    print(
        f"Downloaded {local_path} (transport sha256={actual}; "
        "must pass BMENC1 AEAD decryption before restore)"
    )


def list_objects(endpoint_url: str, bucket: str, prefix: str) -> list[dict]:
    client = _client(endpoint_url)
    items: list[dict] = []
    token = None
    while True:
        params: dict[str, object] = {"Bucket": bucket, "Prefix": prefix}
        if token:
            params["ContinuationToken"] = token
        page = client.list_objects_v2(**params)
        for obj in page.get("Contents", []):
            items.append(
                {
                    "key": obj["Key"],
                    "size": obj["Size"],
                    "last_modified": obj["LastModified"].astimezone(UTC).isoformat(),
                }
            )
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    items.sort(key=lambda item: (item["last_modified"], item["key"]), reverse=True)
    return items


def prune_objects(
    endpoint_url: str,
    bucket: str,
    prefix: str,
    *,
    keep_min: int = 7,
    max_age_days: int = 30,
    apply: bool = False,
    now_utc: datetime | None = None,
) -> dict:
    """Safely prune expired BMENC1 backups while guaranteeing retained valid baselines."""
    if not prefix or not prefix.strip("/"):
        raise SystemExit("REFUSED: prune requires a non-empty prefix.")
    if keep_min < MIN_RETAINED_BASELINES:
        raise SystemExit(
            f"REFUSED: --keep-min must be at least {MIN_RETAINED_BASELINES} to protect recovery."
        )
    if max_age_days < 1:
        raise SystemExit("REFUSED: --max-age-days must be at least 1.")

    client = _client(endpoint_url)
    all_items = list_objects(endpoint_url, bucket, prefix)
    enc_items = [item for item in all_items if item["key"].endswith(".enc")]
    if len(enc_items) <= keep_min:
        return {
            "prefix": prefix,
            "total_enc": len(enc_items),
            "retained": len(enc_items),
            "deleted": [],
            "applied": apply,
        }

    # Verify newest retained baseline is valid BMENC1 before deleting anything.
    newest = enc_items[0]
    head = client.head_object(Bucket=bucket, Key=newest["key"])
    if head.get("Metadata", {}).get("aead_format") != "BMENC1":
        raise SystemExit(
            f"REFUSED: newest object {newest['key']} does not declare aead_format=BMENC1; "
            "aborting prune to prevent losing valid recovery baselines."
        )

    now = now_utc or datetime.now(UTC)
    cutoff = now - timedelta(days=max_age_days)
    all_keys = {item["key"] for item in all_items}
    candidates: list[str] = []
    for idx, item in enumerate(enc_items):
        if idx < keep_min:
            continue
        modified = datetime.fromisoformat(item["last_modified"]).astimezone(UTC)
        if modified < cutoff:
            candidates.append(item["key"])
            if f"{item['key']}.sha256" in all_keys:
                candidates.append(f"{item['key']}.sha256")

    if apply:
        for obj_key in candidates:
            client.delete_object(Bucket=bucket, Key=obj_key)

    return {
        "prefix": prefix,
        "total_enc": len(enc_items),
        "retained": len(enc_items) - sum(1 for k in candidates if k.endswith(".enc")),
        "deleted": candidates,
        "applied": apply,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("upload", "download"):
        sp = sub.add_parser(name)
        sp.add_argument("--endpoint-url", default=os.environ.get("BACKUP_S3_ENDPOINT_URL", ""))
        sp.add_argument("--bucket", default=os.environ.get("BACKUP_S3_BUCKET", ""))
        sp.add_argument("--key", required=True)
        sp.add_argument("--file", required=True, type=Path)

    ls = sub.add_parser("list")
    ls.add_argument("--endpoint-url", default=os.environ.get("BACKUP_S3_ENDPOINT_URL", ""))
    ls.add_argument("--bucket", default=os.environ.get("BACKUP_S3_BUCKET", ""))
    ls.add_argument("--prefix", default="")

    pr = sub.add_parser("prune")
    pr.add_argument("--endpoint-url", default=os.environ.get("BACKUP_S3_ENDPOINT_URL", ""))
    pr.add_argument("--bucket", default=os.environ.get("BACKUP_S3_BUCKET", ""))
    pr.add_argument("--prefix", required=True)
    pr.add_argument("--keep-min", type=int, default=7)
    pr.add_argument("--max-age-days", type=int, default=30)
    pr.add_argument("--apply", action="store_true", default=False)

    args = parser.parse_args(argv)
    if not args.endpoint_url or not args.bucket:
        raise SystemExit("--endpoint-url and --bucket (or BACKUP_S3_* env vars) are required.")
    if args.command == "upload":
        upload(args.endpoint_url, args.bucket, args.key, args.file)
    elif args.command == "download":
        download(args.endpoint_url, args.bucket, args.key, args.file)
    elif args.command == "list":
        print(json.dumps(list_objects(args.endpoint_url, args.bucket, args.prefix), indent=2))
    else:
        result = prune_objects(
            args.endpoint_url,
            args.bucket,
            args.prefix,
            keep_min=args.keep_min,
            max_age_days=args.max_age_days,
            apply=args.apply,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
