#!/usr/bin/env bash
# Authenticated BMENC1 AES-256-GCM WAL segment archiver and restorer for PostgreSQL 18 PITR.
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

usage() {
  cat >&2 <<'EOF'
Usage:
  Archive a WAL segment with BMENC1 AEAD encryption (and optional off-site S3/R2 persistence):
    deploy/wal-archive.sh archive --wal-file PATH --wal-name NAME --output-dir DIR \
      --project PROJECT --passphrase-file FILE [--env-file .env] \
      [--upload-endpoint URL --upload-bucket BUCKET --upload-prefix PREFIX]

  Authenticate and decrypt a BMENC1 WAL segment for PostgreSQL restore_command:
    deploy/wal-archive.sh restore --input PATH.enc --output PATH \
      --project PROJECT --passphrase-file FILE [--wal-name NAME] [--env-file .env]
EOF
  exit 2
}

umask 077
CMD="${1:-}"
[[ -n "$CMD" ]] || usage
shift

ENV_FILE=".env"
PROJECT=""
PASSPHRASE_FILE=""

if [[ "$CMD" == "archive" ]]; then
  WAL_FILE=""
  WAL_NAME=""
  OUTPUT_DIR=""
  UPLOAD_ENDPOINT=""
  UPLOAD_BUCKET=""
  UPLOAD_PREFIX=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --wal-file) WAL_FILE="${2:?}"; shift 2 ;;
      --wal-name) WAL_NAME="${2:?}"; shift 2 ;;
      --output-dir) OUTPUT_DIR="${2:?}"; shift 2 ;;
      --project) PROJECT="${2:?}"; shift 2 ;;
      --passphrase-file) PASSPHRASE_FILE="${2:?}"; shift 2 ;;
      --env-file) ENV_FILE="${2:?}"; shift 2 ;;
      --upload-endpoint) UPLOAD_ENDPOINT="${2:?}"; shift 2 ;;
      --upload-bucket) UPLOAD_BUCKET="${2:?}"; shift 2 ;;
      --upload-prefix) UPLOAD_PREFIX="${2:?}"; shift 2 ;;
      *) usage ;;
    esac
  done
  [[ -f "$WAL_FILE" && -n "$WAL_NAME" && -n "$OUTPUT_DIR" && -n "$PROJECT" && -s "$PASSPHRASE_FILE" ]] || usage
  bytemoot_validate_project "$PROJECT"
  mkdir -p "$OUTPUT_DIR"
  chmod 700 "$OUTPUT_DIR"

  dest="${OUTPUT_DIR}/${WAL_NAME}.enc"
  if [[ -f "$dest" ]]; then
    echo "REFUSED: encrypted WAL segment already exists: ${dest}" >&2
    exit 2
  fi

  t0_ms="$(date +%s%3N)"
  bytemoot_run_backup_crypto "$ENV_FILE" encrypt \
    --input "$WAL_FILE" \
    --output "$dest" \
    --passphrase-file "$PASSPHRASE_FILE" \
    --project "$PROJECT" \
    --backup-kind wal \
    --wal-name "$WAL_NAME" >/dev/null
  (cd "$OUTPUT_DIR" && sha256sum "$(basename "$dest")" > "$(basename "$dest").sha256")
  t1_ms="$(date +%s%3N)"
  echo "LOCAL_WAL_AEAD_ARCHIVE_MS=$((t1_ms - t0_ms)) file=${dest}"

  if [[ -n "$UPLOAD_ENDPOINT" && -n "$UPLOAD_BUCKET" ]]; then
    key="${UPLOAD_PREFIX:+${UPLOAD_PREFIX%/}/}${WAL_NAME}.enc"
    t2_ms="$(date +%s%3N)"
    bytemoot_run_offsite_backup "$ENV_FILE" upload \
      --endpoint-url "$UPLOAD_ENDPOINT" \
      --bucket "$UPLOAD_BUCKET" \
      --key "$key" \
      --file "$dest"
    t3_ms="$(date +%s%3N)"
    echo "OFFSITE_WAL_PERSIST_MS=$((t3_ms - t2_ms)) key=${key}"
  fi
elif [[ "$CMD" == "restore" ]]; then
  INPUT_FILE=""
  OUTPUT_FILE=""
  WAL_NAME=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --input) INPUT_FILE="${2:?}"; shift 2 ;;
      --output) OUTPUT_FILE="${2:?}"; shift 2 ;;
      --wal-name) WAL_NAME="${2:?}"; shift 2 ;;
      --project) PROJECT="${2:?}"; shift 2 ;;
      --passphrase-file) PASSPHRASE_FILE="${2:?}"; shift 2 ;;
      --env-file) ENV_FILE="${2:?}"; shift 2 ;;
      *) usage ;;
    esac
  done
  [[ -f "$INPUT_FILE" && -n "$OUTPUT_FILE" && -n "$PROJECT" && -s "$PASSPHRASE_FILE" ]] || usage
  bytemoot_validate_project "$PROJECT"
  if [[ -z "$WAL_NAME" ]]; then
    base_name="$(basename "$INPUT_FILE")"
    WAL_NAME="${base_name%.enc}"
  fi
  bytemoot_run_backup_crypto "$ENV_FILE" decrypt \
    --input "$INPUT_FILE" \
    --output "$OUTPUT_FILE" \
    --passphrase-file "$PASSPHRASE_FILE" \
    --expect-project "$PROJECT" \
    --expect-kind wal \
    --expect-wal-name "$WAL_NAME" \
    --historical-restore >/dev/null
else
  usage
fi
