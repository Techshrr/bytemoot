#!/usr/bin/env bash
# Package and authenticate a PostgreSQL 18 PITR bundle (basebackup + WAL archive) with BMENC1 AES-256-GCM.
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

usage() {
  cat >&2 <<'EOF'
Usage:
  Package and AEAD-encrypt a PITR basebackup + WAL archive directory:
    deploy/pitr-backup.sh package --basebackup FILE --wal-dir DIR --output FILE.tar.gz.enc \
      --project PROJECT --passphrase-file FILE [--target-time ISO_OR_PG_TS] [--env-file .env]

  Authenticate, decrypt, and safely extract a BMENC1 PITR bundle:
    deploy/pitr-backup.sh extract --input FILE.tar.gz.enc --dest-dir DIR \
      --project PROJECT --passphrase-file FILE [--max-age-hours H] [--env-file .env]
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

if [[ "$CMD" == "package" ]]; then
  BASEBACKUP=""
  WAL_DIR=""
  OUTPUT_FILE=""
  TARGET_TIME=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --basebackup) BASEBACKUP="${2:?}"; shift 2 ;;
      --wal-dir) WAL_DIR="${2:?}"; shift 2 ;;
      --output) OUTPUT_FILE="${2:?}"; shift 2 ;;
      --project) PROJECT="${2:?}"; shift 2 ;;
      --passphrase-file) PASSPHRASE_FILE="${2:?}"; shift 2 ;;
      --target-time) TARGET_TIME="${2:?}"; shift 2 ;;
      --env-file) ENV_FILE="${2:?}"; shift 2 ;;
      *) usage ;;
    esac
  done
  [[ -f "$BASEBACKUP" && -d "$WAL_DIR" && -n "$OUTPUT_FILE" && -n "$PROJECT" && -s "$PASSPHRASE_FILE" ]] || usage
  bytemoot_validate_project "$PROJECT"

  out_dir="$(dirname "$OUTPUT_FILE")"
  mkdir -p "$out_dir"
  chmod 700 "$out_dir"
  work_dir="$(mktemp -d "${out_dir}/pitr-work.XXXXXXXX")"
  trap 'rm -rf -- "$work_dir"' EXIT
  mkdir -p "${work_dir}/bundle"
  chmod 700 "${work_dir}/bundle"

  backup_id="$(python3 -c 'import uuid; print(uuid.uuid4())')"
  created_iso="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  cp "$BASEBACKUP" "${work_dir}/bundle/base.tar.gz"
  tar -C "$WAL_DIR" -czf "${work_dir}/bundle/wal-archive.tar.gz" .
  python3 - "${work_dir}/bundle/pitr-metadata.json" "$backup_id" "$PROJECT" "$created_iso" "$TARGET_TIME" <<'PY'
import json, sys
from pathlib import Path
out, backup_id, project, created_iso, target_time = sys.argv[1:]
Path(out).write_text(json.dumps({
    "version": 2,
    "encryption_format": "BMENC1-AES-256-GCM",
    "backup_id": backup_id,
    "project": project,
    "backup_kind": "pitr",
    "created_at_utc": created_iso,
    "target_time": target_time,
}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
  (
    cd "${work_dir}/bundle"
    find . -type f ! -name SHA256SUMS | LC_ALL=C sort | sed 's|^\./||' | xargs -r sha256sum > SHA256SUMS
  )

  payload_tar="${work_dir}/pitr-payload.tar.gz"
  tar -C "${work_dir}/bundle" -czf "$payload_tar" .
  chmod 600 "$payload_tar"

  bytemoot_run_backup_crypto "$ENV_FILE" encrypt \
    --input "$payload_tar" \
    --output "$OUTPUT_FILE" \
    --passphrase-file "$PASSPHRASE_FILE" \
    --project "$PROJECT" \
    --backup-kind pitr \
    --backup-id "$backup_id" \
    --created-at "$created_iso" >/dev/null
  rm -f "$payload_tar"

  bytemoot_run_backup_crypto "$ENV_FILE" verify \
    --input "$OUTPUT_FILE" \
    --passphrase-file "$PASSPHRASE_FILE" \
    --expect-project "$PROJECT" \
    --expect-kind pitr \
    --expect-backup-id "$backup_id" >/dev/null

  (cd "$out_dir" && sha256sum "$(basename "$OUTPUT_FILE")" > "$(basename "$OUTPUT_FILE").sha256")
  printf 'Created AEAD-authenticated PITR bundle (backup_id=%s): %s\n' "$backup_id" "$OUTPUT_FILE"
elif [[ "$CMD" == "extract" ]]; then
  INPUT_FILE=""
  DEST_DIR=""
  MAX_AGE_HOURS=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --input) INPUT_FILE="${2:?}"; shift 2 ;;
      --dest-dir) DEST_DIR="${2:?}"; shift 2 ;;
      --project) PROJECT="${2:?}"; shift 2 ;;
      --passphrase-file) PASSPHRASE_FILE="${2:?}"; shift 2 ;;
      --max-age-hours) MAX_AGE_HOURS="${2:?}"; shift 2 ;;
      --env-file) ENV_FILE="${2:?}"; shift 2 ;;
      *) usage ;;
    esac
  done
  [[ -f "$INPUT_FILE" && -n "$DEST_DIR" && -n "$PROJECT" && -s "$PASSPHRASE_FILE" ]] || usage
  bytemoot_validate_project "$PROJECT"

  if [[ -f "${INPUT_FILE}.sha256" ]]; then
    (cd "$(dirname "$INPUT_FILE")" && sha256sum -c "$(basename "${INPUT_FILE}.sha256")")
  fi
  mkdir -p "$DEST_DIR"
  chmod 700 "$DEST_DIR"
  stage_dir="$(mktemp -d "${DEST_DIR}/.pitr-stage.XXXXXXXX")"
  chmod 700 "$stage_dir"
  trap 'rm -rf -- "$stage_dir"' EXIT

  dec_archive="${stage_dir}/pitr-authenticated.tar.gz"
  dec_args=(
    decrypt
    --input "$INPUT_FILE"
    --output "$dec_archive"
    --passphrase-file "$PASSPHRASE_FILE"
    --expect-project "$PROJECT"
    --expect-kind pitr
  )
  if [[ -n "$MAX_AGE_HOURS" ]]; then
    dec_args+=(--max-age-hours "$MAX_AGE_HOURS")
  fi
  auth_json="$(bytemoot_run_backup_crypto "$ENV_FILE" "${dec_args[@]}")"
  bytemoot_run_backup_crypto "$ENV_FILE" safe-extract --archive "$dec_archive" --dest-dir "$DEST_DIR" >/dev/null
  rm -f "$dec_archive"
  (cd "$DEST_DIR" && sha256sum -c SHA256SUMS)
  python3 - "$auth_json" "${DEST_DIR}/pitr-metadata.json" <<'PY'
import json, sys
from pathlib import Path
auth = json.loads(sys.argv[1])["metadata"]
inner = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
for key in ("backup_id", "project", "backup_kind", "created_at_utc"):
    if auth.get(key) != inner.get(key):
        raise SystemExit(f"PITR metadata mismatch for {key}")
print(f"Verified AEAD PITR bundle: backup_id={auth['backup_id']} project={auth['project']} created_at={auth['created_at_utc']}")
PY
else
  usage
fi
