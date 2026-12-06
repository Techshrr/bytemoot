#!/usr/bin/env bash
# Scheduled encrypted off-site full backup, verified upload, safe retention pruning,
# and Prometheus textfile metrics publisher for ByteMoot production (F-01).
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

ENV_FILE="${1:-.env}"
if [[ "$ENV_FILE" == "--env-file" ]]; then
  ENV_FILE="${2:-.env}"
fi
[[ -f "$ENV_FILE" ]] || { echo "ERROR: env file not found: $ENV_FILE" >&2; exit 2; }

PROJECT="$(bytemoot_env_get "$ENV_FILE" COMPOSE_PROJECT_NAME "bytemoot-prod")"
bytemoot_validate_project "$PROJECT"

SECRETS_DIR="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_SECRETS_DIR deploy/secrets)"
PASSPHRASE_FILE="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_BACKUP_PASSPHRASE_FILE "${SECRETS_DIR}/backup_passphrase")"
ENDPOINT_URL="$(bytemoot_env_get "$ENV_FILE" BACKUP_S3_ENDPOINT_URL "")"
BUCKET="$(bytemoot_env_get "$ENV_FILE" BACKUP_S3_BUCKET "")"
REGION="$(bytemoot_env_get "$ENV_FILE" BACKUP_S3_REGION "auto")"
FULL_PREFIX="$(bytemoot_env_get "$ENV_FILE" BACKUP_FULL_PREFIX "${PROJECT}/full")"
WAL_PREFIX="$(bytemoot_env_get "$ENV_FILE" BACKUP_WAL_PREFIX "${PROJECT}/wal")"
KEEP_MIN="$(bytemoot_env_get "$ENV_FILE" BACKUP_KEEP_MIN "7")"
MAX_AGE_DAYS="$(bytemoot_env_get "$ENV_FILE" BACKUP_MAX_AGE_DAYS "30")"
WAL_MAX_AGE_DAYS="$(bytemoot_env_get "$ENV_FILE" BACKUP_WAL_MAX_AGE_DAYS "35")"
BACKUP_OUT_DIR="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_BACKUP_LOCAL_DIR "/var/backups/bytemoot")"
METRICS_DIR="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_METRICS_DIR "./deploy/metrics")"
METRICS_FILE="${METRICS_DIR}/bytemoot-backup.prom"

[[ -s "$PASSPHRASE_FILE" ]] || { echo "ERROR: backup passphrase file missing: $PASSPHRASE_FILE" >&2; exit 2; }
[[ -n "$ENDPOINT_URL" && -n "$BUCKET" ]] || {
  echo "ERROR: BACKUP_S3_ENDPOINT_URL and BACKUP_S3_BUCKET must be configured in $ENV_FILE" >&2
  exit 2
}

export BACKUP_S3_REGION="$REGION"
export BACKUP_S3_ENDPOINT_URL="$ENDPOINT_URL"
export BACKUP_S3_BUCKET="$BUCKET"
export BACKUP_S3_ACCESS_KEY_ID_FILE="${SECRETS_DIR}/backup_s3_access_key_id"
export BACKUP_S3_SECRET_ACCESS_KEY_FILE="${SECRETS_DIR}/backup_s3_secret_access_key"

START_TS="$(date +%s)"
LAST_SUCCESS_TS="0"
if [[ -f "$METRICS_FILE" ]]; then
  LAST_SUCCESS_TS="$(awk '/^bytemoot_backup_last_success_timestamp_seconds / { print $2 }' "$METRICS_FILE" || echo 0)"
fi
LAST_SIZE_BYTES="0"

write_metrics() {
  local exit_code="$1"
  local now_ts
  now_ts="$(date +%s)"
  local duration=$((now_ts - START_TS))
  if [[ "$exit_code" -eq 0 ]]; then
    LAST_SUCCESS_TS="$now_ts"
  fi
  mkdir -p "$METRICS_DIR"
  local tmp
  tmp="$(mktemp "${METRICS_DIR}/.bytemoot-backup.prom.XXXXXX")"
  cat > "$tmp" <<EOF
# HELP bytemoot_backup_last_success_timestamp_seconds Unix timestamp of last verified encrypted off-site full backup.
# TYPE bytemoot_backup_last_success_timestamp_seconds gauge
bytemoot_backup_last_success_timestamp_seconds ${LAST_SUCCESS_TS}
# HELP bytemoot_backup_last_exit_code Exit code of the most recent scheduled backup run (0 = success).
# TYPE bytemoot_backup_last_exit_code gauge
bytemoot_backup_last_exit_code ${exit_code}
# HELP bytemoot_backup_last_size_bytes Size in bytes of the most recently uploaded BMENC1 full backup archive.
# TYPE bytemoot_backup_last_size_bytes gauge
bytemoot_backup_last_size_bytes ${LAST_SIZE_BYTES}
# HELP bytemoot_backup_last_duration_seconds Duration in seconds of the most recent scheduled backup run.
# TYPE bytemoot_backup_last_duration_seconds gauge
bytemoot_backup_last_duration_seconds ${duration}
EOF
  chmod 644 "$tmp"
  mv -f "$tmp" "$METRICS_FILE"
}

trap 'rc=$?; write_metrics "$rc"; exit "$rc"' EXIT

mkdir -p "$BACKUP_OUT_DIR"
chmod 700 "$BACKUP_OUT_DIR"

run_dir="$(mktemp -d "${BACKUP_OUT_DIR}/run.XXXXXXXX")"
chmod 700 "$run_dir"
cleanup_run_dir() { rm -rf -- "$run_dir"; }

echo "Starting scheduled BMENC1 full backup for ${PROJECT}..."
if ! bash deploy/backup.sh \
  --env-file "$ENV_FILE" \
  --project "$PROJECT" \
  --include-media \
  --encrypt-passphrase-file "$PASSPHRASE_FILE" \
  --output-dir "$run_dir"; then
  cleanup_run_dir
  exit 1
fi

mapfile -t RUN_ENCS < <(find "$run_dir" -maxdepth 1 -type f -name "bytemoot-${PROJECT}-*.tar.gz.enc")
if [[ ${#RUN_ENCS[@]} -ne 1 || ! -s "${RUN_ENCS[0]}" ]]; then
  echo "ERROR: expected exactly one encrypted archive in ${run_dir}" >&2
  cleanup_run_dir
  exit 1
fi
src_enc="${RUN_ENCS[0]}"
ENC_FILE="${BACKUP_OUT_DIR}/$(basename "$src_enc")"
mv -f "$src_enc" "$ENC_FILE"
if [[ -f "${src_enc}.sha256" ]]; then
  mv -f "${src_enc}.sha256" "${ENC_FILE}.sha256"
fi
cleanup_run_dir
LAST_SIZE_BYTES="$(wc -c < "$ENC_FILE" | tr -d ' ')"

REMOTE_KEY="${FULL_PREFIX%/}/$(basename "$ENC_FILE")"
echo "Uploading verified BMENC1 archive to s3://${BUCKET}/${REMOTE_KEY}..."
bytemoot_run_offsite_backup "$ENV_FILE" upload \
  --endpoint-url "$ENDPOINT_URL" \
  --bucket "$BUCKET" \
  --key "$REMOTE_KEY" \
  --file "$ENC_FILE"
if [[ -f "${ENC_FILE}.sha256" ]]; then
  bytemoot_run_offsite_backup "$ENV_FILE" upload \
    --endpoint-url "$ENDPOINT_URL" \
    --bucket "$BUCKET" \
    --key "${REMOTE_KEY}.sha256" \
    --file "${ENC_FILE}.sha256"
fi

echo "Applying safe retention policy on ${FULL_PREFIX} (keep_min=${KEEP_MIN}, max_age_days=${MAX_AGE_DAYS})..."
bytemoot_run_offsite_backup "$ENV_FILE" prune \
  --endpoint-url "$ENDPOINT_URL" \
  --bucket "$BUCKET" \
  --prefix "${FULL_PREFIX%/}/" \
  --keep-min "$KEEP_MIN" \
  --max-age-days "$MAX_AGE_DAYS" \
  --apply

if [[ "$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_PITR_ENABLED "0")" == "1" ]]; then
  echo "Applying safe WAL retention policy on ${WAL_PREFIX} (keep_min=2, max_age_days=${WAL_MAX_AGE_DAYS})..."
  bytemoot_run_offsite_backup "$ENV_FILE" prune \
    --endpoint-url "$ENDPOINT_URL" \
    --bucket "$BUCKET" \
    --prefix "${WAL_PREFIX%/}/" \
    --keep-min 2 \
    --max-age-days "$WAL_MAX_AGE_DAYS" \
    --apply
fi

# Retain at most the 2 newest local encrypted bundles on the host to prevent disk exhaustion.
mapfile -t LOCAL_ENCS < <(ls -1t "${BACKUP_OUT_DIR}/${PROJECT}-"*.tar.gz.enc 2>/dev/null || true)
if (( ${#LOCAL_ENCS[@]} > 2 )); then
  for old_enc in "${LOCAL_ENCS[@]:2}"; do
    rm -f "$old_enc" "${old_enc}.sha256"
  done
fi

echo "SCHEDULED BACKUP PASS: uploaded s3://${BUCKET}/${REMOTE_KEY} (${LAST_SIZE_BYTES} bytes)"
