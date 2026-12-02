#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

usage() {
  cat >&2 <<'EOF'
BLOCKED: invalid arguments.
Usage:
  Legacy staging dump:
    deploy/backup.sh --staging bytemoot-staging OUTPUT.dump
  Full verified backup bundle (optional media copy + BMENC1 AES-256-GCM AEAD encryption):
    deploy/backup.sh --project <bytemoot-prod|bytemoot-staging|bytemoot-drill> --output-dir DIR \
      [--env-file .env] [--include-media] [--encrypt-passphrase-file FILE] [--backup-kind KIND] \
      [--maintenance-actor OPERATOR]
EOF
  exit 2
}

umask 077

# Legacy mode preserved for backward compatibility (unencrypted local staging dump only).
if [[ "${1:-}" == "--staging" ]]; then
  if [[ $# -ne 3 || ! "$2" =~ ^bytemoot-(staging|drill)(-[a-z0-9]+)*$ ]]; then
    usage
  fi
  project="$2"
  output="$3"
  mapfile -t containers < <(
    docker ps --quiet --filter "label=com.docker.compose.project=$project" \
      --filter 'label=com.docker.compose.service=postgres'
  )
  if [[ ${#containers[@]} -ne 1 ]]; then
    echo 'Expected exactly one running PostgreSQL container for the staging project.' >&2
    exit 2
  fi
  temp="$(mktemp -- "${output}.partial.XXXXXXXX")"
  trap 'rm -f -- "$temp"' EXIT
  docker exec --user postgres "${containers[0]}" sh -ec '
    exec pg_dump --username "$POSTGRES_USER" --format custom --dbname "$POSTGRES_DB"
  ' > "$temp"
  docker exec --interactive "${containers[0]}" pg_restore --exit-on-error --file=/dev/null < "$temp"
  ln -T -- "$temp" "$output"
  printf 'Created staging backup %s\n' "$output"
  exit 0
fi

PROJECT=""
OUTPUT_DIR=""
ENV_FILE=".env"
INCLUDE_MEDIA=0
ENCRYPT_PASSPHRASE_FILE=""
BACKUP_KIND="full"
MAINTENANCE_ACTOR=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project) PROJECT="${2:?--project requires a value}"; shift 2 ;;
    --output-dir) OUTPUT_DIR="${2:?--output-dir requires a path}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file requires a path}"; shift 2 ;;
    --include-media) INCLUDE_MEDIA=1; shift ;;
    --encrypt-passphrase-file) ENCRYPT_PASSPHRASE_FILE="${2:?--encrypt-passphrase-file requires a path}"; shift 2 ;;
    --backup-kind) BACKUP_KIND="${2:?--backup-kind requires a value}"; shift 2 ;;
    --maintenance-actor) MAINTENANCE_ACTOR="${2:?--maintenance-actor requires a username}"; shift 2 ;;
    *) usage ;;
  esac
done

[[ -n "$PROJECT" && -n "$OUTPUT_DIR" ]] || usage
bytemoot_validate_project "$PROJECT"

if [[ -n "$ENCRYPT_PASSPHRASE_FILE" ]]; then
  [[ -s "$ENCRYPT_PASSPHRASE_FILE" ]] || { echo "ERROR: passphrase file missing or empty: ${ENCRYPT_PASSPHRASE_FILE}" >&2; exit 1; }
fi

mapfile -t pg_containers < <(
  docker ps --quiet --filter "label=com.docker.compose.project=${PROJECT}" \
    --filter 'label=com.docker.compose.service=postgres'
)
if [[ ${#pg_containers[@]} -ne 1 ]]; then
  echo "Expected exactly one running PostgreSQL container for project '${PROJECT}'." >&2
  exit 2
fi

mapfile -t web_containers < <(
  docker ps --quiet --filter "label=com.docker.compose.project=${PROJECT}" \
    --filter 'label=com.docker.compose.service=web'
)

mkdir -p "$OUTPUT_DIR"
chmod 700 "$OUTPUT_DIR"
work_dir="$(mktemp -d "${OUTPUT_DIR}/work.XXXXXXXX")"
maintenance_enabled=0

cleanup() {
  if [[ "$maintenance_enabled" -eq 1 && ${#web_containers[@]} -eq 1 ]]; then
    docker exec "${web_containers[0]}" python manage.py set_maintenance off \
      --actor "$MAINTENANCE_ACTOR" --reason "Backup snapshot window completed" >/dev/null 2>&1 || true
  fi
  if [[ ${#web_containers[@]} -eq 1 ]]; then
    docker exec "${web_containers[0]}" rm -rf /tmp/bytemoot-media-export >/dev/null 2>&1 || true
  fi
  rm -rf -- "$work_dir"
}
trap cleanup EXIT

bundle_src="${work_dir}/bundle"
mkdir -p "$bundle_src"
chmod 700 "$bundle_src"

ts="$(date -u +%Y%m%dT%H%M%SZ)"
created_iso="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
backup_id="$(python3 -c 'import uuid; print(uuid.uuid4())')"
dump_file="${bundle_src}/database.dump"
manifest_file="${bundle_src}/media-manifest.ndjson"
meta_file="${bundle_src}/backup-metadata.json"
consistency_mode="online-manifest-verified"

if [[ -n "$MAINTENANCE_ACTOR" && ${#web_containers[@]} -eq 1 ]]; then
  echo "Entering maintenance window for strict DB+media snapshot consistency..."
  docker exec "${web_containers[0]}" python manage.py set_maintenance on \
    --actor "$MAINTENANCE_ACTOR" --reason "Consistent DB+media backup (${backup_id})" >/dev/null
  maintenance_enabled=1
  consistency_mode="maintenance-quiesced"
fi

db_dump_utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "Dumping PostgreSQL database for project ${PROJECT}..."
docker exec --user postgres "${pg_containers[0]}" sh -ec '
  exec pg_dump --username "$POSTGRES_USER" --format custom --dbname "$POSTGRES_DB"
' > "$dump_file"

echo "Verifying PostgreSQL archive integrity via pg_restore decode..."
docker exec --interactive "${pg_containers[0]}" pg_restore --exit-on-error --file=/dev/null < "$dump_file"

media_export_utc=""
if [[ ${#web_containers[@]} -eq 1 ]]; then
  echo "Exporting media manifest..."
  docker exec "${web_containers[0]}" python manage.py export_media_manifest > "$manifest_file"
  if [[ "$INCLUDE_MEDIA" -eq 1 ]]; then
    media_export_utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "Copying active media objects into backup bundle..."
    docker exec "${web_containers[0]}" sh -ec '
      rm -rf /tmp/bytemoot-media-export && mkdir -p /tmp/bytemoot-media-export
      python manage.py copy_media_objects --backup-directory /tmp/bytemoot-media-export --apply
    '
    mkdir -p "${bundle_src}/media"
    # Stream tar directly out of container instead of extra host copies.
    docker exec "${web_containers[0]}" tar -C /tmp/bytemoot-media-export -cf - . \
      | tar -C "${bundle_src}/media" -xf -
    docker exec "${web_containers[0]}" rm -rf /tmp/bytemoot-media-export

    # Verify every active object in media-manifest.ndjson exists in bundle/media with matching SHA-256.
    python3 - "$manifest_file" "${bundle_src}/media" <<'PY'
import hashlib, json, sys
from pathlib import Path
manifest_path, media_root = Path(sys.argv[1]), Path(sys.argv[2])
checked = 0
for line in manifest_path.read_text(encoding="utf-8").splitlines():
    if not line.strip():
        continue
    row = json.loads(line)
    if "storage_key" not in row or row.get("status") != "ACTIVE":
        continue
    target = media_root / row["storage_key"]
    if not target.is_file():
        raise SystemExit(f"ERROR: active media object missing from backup bundle: {row['storage_key']}")
    actual = hashlib.sha256(target.read_bytes()).hexdigest()
    if actual != row["sha256"]:
        raise SystemExit(f"ERROR: media checksum drift during backup for {row['storage_key']}")
    checked += 1
print(f"Verified DB/media snapshot consistency for {checked} active media object(s).")
PY
  fi
fi

if [[ "$maintenance_enabled" -eq 1 ]]; then
  docker exec "${web_containers[0]}" python manage.py set_maintenance off \
    --actor "$MAINTENANCE_ACTOR" --reason "Backup snapshot window completed (${backup_id})" >/dev/null
  maintenance_enabled=0
fi

image_ref="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_IMAGE unknown 2>/dev/null || echo unknown)"
enc_format="NONE"
if [[ -n "$ENCRYPT_PASSPHRASE_FILE" ]]; then
  enc_format="BMENC1-AES-256-GCM"
fi
python3 - "$meta_file" "$backup_id" "$PROJECT" "$BACKUP_KIND" "$created_iso" "$image_ref" "$INCLUDE_MEDIA" "$enc_format" "$consistency_mode" "$db_dump_utc" "$media_export_utc" <<'PY'
import json, sys
from pathlib import Path
(
    out, backup_id, project, backup_kind, created_iso, image_ref,
    include_media, enc_format, consistency_mode, db_dump_utc, media_export_utc,
) = sys.argv[1:]
payload = {
    "version": 2,
    "encryption_format": enc_format,
    "backup_id": backup_id,
    "project": project,
    "backup_kind": backup_kind,
    "created_at_utc": created_iso,
    "db_dump_utc": db_dump_utc,
    "consistency_mode": consistency_mode,
    "image": image_ref,
    "include_media": include_media == "1",
}
if media_export_utc:
    payload["media_export_utc"] = media_export_utc
Path(out).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY

(
  cd "$bundle_src"
  find . -type f ! -name SHA256SUMS | LC_ALL=C sort | sed 's|^\./||' | xargs -r sha256sum > SHA256SUMS
)

if [[ -n "$ENCRYPT_PASSPHRASE_FILE" ]]; then
  payload_tar="${work_dir}/payload.tar.gz"
  tar -C "$bundle_src" -czf "$payload_tar" .
  chmod 600 "$payload_tar"

  bundle="${OUTPUT_DIR}/bytemoot-${PROJECT}-${ts}.tar.gz.enc"
  echo "Encrypting backup with BMENC1 chunked AES-256-GCM (PBKDF2-HMAC-SHA256 600000 iter)..."
  bytemoot_run_backup_crypto "$ENV_FILE" encrypt \
    --input "$payload_tar" \
    --output "$bundle" \
    --passphrase-file "$ENCRYPT_PASSPHRASE_FILE" \
    --project "$PROJECT" \
    --backup-kind "$BACKUP_KIND" \
    --backup-id "$backup_id" \
    --created-at "$created_iso" \
    --image "$image_ref" >/dev/null
  rm -f "$payload_tar"

  echo "Verifying BMENC1 AEAD ciphertext, header, and final-chunk authentication..."
  bytemoot_run_backup_crypto "$ENV_FILE" verify \
    --input "$bundle" \
    --passphrase-file "$ENCRYPT_PASSPHRASE_FILE" \
    --expect-project "$PROJECT" \
    --expect-kind "$BACKUP_KIND" \
    --expect-backup-id "$backup_id" >/dev/null

  # Transport-level SHA-256 checksum (supplements—never replaces—AEAD authentication).
  (cd "$OUTPUT_DIR" && sha256sum "$(basename "$bundle")" > "$(basename "$bundle").sha256")
  printf 'Created AEAD-authenticated encrypted backup (backup_id=%s): %s\n' "$backup_id" "$bundle"
else
  bundle_dir="${OUTPUT_DIR}/bytemoot-${PROJECT}-${ts}"
  mv "$bundle_src" "$bundle_dir"
  printf 'Created verified local backup bundle (backup_id=%s): %s\n' "$backup_id" "$bundle_dir"
fi
