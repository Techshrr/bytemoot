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
  Full verified backup bundle (optional media copy + AES-256 encryption):
    deploy/backup.sh --project <bytemoot-prod|bytemoot-staging|bytemoot-drill> --output-dir DIR [--env-file .env] [--include-media] [--encrypt-passphrase-file FILE]
EOF
  exit 2
}

umask 077

# Legacy mode preserved for backward compatibility.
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
  # Decode table data as well as the archive header before publishing the backup.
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

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project) PROJECT="${2:?--project requires a value}"; shift 2 ;;
    --output-dir) OUTPUT_DIR="${2:?--output-dir requires a path}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file requires a path}"; shift 2 ;;
    --include-media) INCLUDE_MEDIA=1; shift ;;
    --encrypt-passphrase-file) ENCRYPT_PASSPHRASE_FILE="${2:?--encrypt-passphrase-file requires a path}"; shift 2 ;;
    *) usage ;;
  esac
done

[[ -n "$PROJECT" && -n "$OUTPUT_DIR" ]] || usage
bytemoot_validate_project "$PROJECT"

if [[ -n "$ENCRYPT_PASSPHRASE_FILE" ]]; then
  command -v openssl >/dev/null || { echo 'ERROR: openssl required for encrypted backups.' >&2; exit 1; }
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
trap 'rm -rf -- "$work_dir"' EXIT

ts="$(date -u +%Y%m%dT%H%M%SZ)"
dump_file="${work_dir}/database.dump"
manifest_file="${work_dir}/media-manifest.ndjson"
meta_file="${work_dir}/backup-metadata.json"

echo "Dumping PostgreSQL database for project ${PROJECT}..."
docker exec --user postgres "${pg_containers[0]}" sh -ec '
  exec pg_dump --username "$POSTGRES_USER" --format custom --dbname "$POSTGRES_DB"
' > "$dump_file"

echo "Verifying PostgreSQL archive integrity via pg_restore decode..."
docker exec --interactive "${pg_containers[0]}" pg_restore --exit-on-error --file=/dev/null < "$dump_file"

if [[ ${#web_containers[@]} -eq 1 ]]; then
  echo "Exporting media manifest..."
  docker exec "${web_containers[0]}" python manage.py export_media_manifest > "$manifest_file"
  if [[ "$INCLUDE_MEDIA" -eq 1 ]]; then
    echo "Copying active media objects into backup bundle..."
    docker exec "${web_containers[0]}" sh -ec '
      rm -rf /tmp/bytemoot-media-export && mkdir -p /tmp/bytemoot-media-export
      python manage.py copy_media_objects --backup-directory /tmp/bytemoot-media-export --apply
    '
    mkdir -p "${work_dir}/media"
    docker cp "${web_containers[0]}:/tmp/bytemoot-media-export/." "${work_dir}/media/"
    docker exec "${web_containers[0]}" rm -rf /tmp/bytemoot-media-export
  fi
fi

image_ref="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_IMAGE unknown 2>/dev/null || echo unknown)"
python3 - "$meta_file" "$PROJECT" "$ts" "$image_ref" "$INCLUDE_MEDIA" <<'PY'
import json, sys
from pathlib import Path
out, project, ts, image_ref, include_media = sys.argv[1:]
Path(out).write_text(json.dumps({
    "version": 1,
    "project": project,
    "created_at_utc": ts,
    "image": image_ref,
    "include_media": include_media == "1",
}, indent=2) + "\n", encoding="utf-8")
PY

(
  cd "$work_dir"
  find . -type f ! -name SHA256SUMS | LC_ALL=C sort | sed 's|^\./||' | xargs -r sha256sum > SHA256SUMS
)

if [[ -n "$ENCRYPT_PASSPHRASE_FILE" ]]; then
  bundle="${OUTPUT_DIR}/bytemoot-${PROJECT}-${ts}.tar.gz.enc"
  tar -C "$work_dir" -czf - . | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -md sha256 \
    -pass "file:${ENCRYPT_PASSPHRASE_FILE}" -out "$bundle"
  # Verify decryption stream and tar listing without exposing contents to disk.
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
    -pass "file:${ENCRYPT_PASSPHRASE_FILE}" -in "$bundle" | tar -tzf - >/dev/null
  (cd "$OUTPUT_DIR" && sha256sum "$(basename "$bundle")" > "$(basename "$bundle").sha256")
  printf 'Created verified encrypted backup: %s\n' "$bundle"
else
  bundle_dir="${OUTPUT_DIR}/bytemoot-${PROJECT}-${ts}"
  mv "$work_dir" "$bundle_dir"
  trap - EXIT
  printf 'Created verified backup bundle: %s\n' "$bundle_dir"
fi
