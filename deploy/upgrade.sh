#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

APPROVED=0
ROLLBACK=0
TARGET_IMAGE=""
ENV_FILE=".env"
BACKUP_DIR=""
BACKUP_PASSPHRASE_FILE=""
STATE_DIR="${BYTEMOOT_STATE_DIR:-./private/release-state}"

usage() {
  cat >&2 <<'EOF'
Usage:
  Upgrade:
    BYTEMOOT_RELEASE_READY=true deploy/upgrade.sh --approved --image ghcr.io/<repo>@sha256:<digest> [--env-file .env] [--backup-dir DIR] [--encrypt-passphrase-file FILE]
  Rollback (keeps forward-compatible DB schema; never reverses migrations automatically):
    BYTEMOOT_RELEASE_READY=true deploy/upgrade.sh --approved --rollback --image ghcr.io/<repo>@sha256:<digest> [--env-file .env]
EOF
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --approved) APPROVED=1; shift ;;
    --rollback) ROLLBACK=1; shift ;;
    --image) TARGET_IMAGE="${2:?--image requires a GHCR SHA256 digest}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file requires a path}"; shift 2 ;;
    --backup-dir) BACKUP_DIR="${2:?--backup-dir requires a path}"; shift 2 ;;
    --encrypt-passphrase-file) BACKUP_PASSPHRASE_FILE="${2:?--encrypt-passphrase-file requires a path}"; shift 2 ;;
    --state-dir) STATE_DIR="${2:?--state-dir requires a path}"; shift 2 ;;
    *) usage ;;
  esac
done

if [[ "$APPROVED" -ne 1 ]]; then
  echo 'REFUSED: owner approval required (--approved).' >&2
  exit 2
fi
if [[ "${BYTEMOOT_RELEASE_READY:-}" != 'true' ]]; then
  echo 'REFUSED: readiness gate closed (set BYTEMOOT_RELEASE_READY=true after owner approval).' >&2
  exit 2
fi
[[ -n "$TARGET_IMAGE" ]] || usage

bash scripts/preflight.sh "$ENV_FILE"
bytemoot_validate_digest "$TARGET_IMAGE"

PROJECT="$(bytemoot_env_get "$ENV_FILE" COMPOSE_PROJECT_NAME)"
PREVIOUS_IMAGE="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_IMAGE)"
bytemoot_validate_project "$PROJECT"

bytemoot_build_compose_args "$ENV_FILE"
bytemoot_wait_db_redis 30

# Mandatory pre-upgrade verified backup before pulling/migrating (skipped only on explicit rollback).
if [[ "$ROLLBACK" -eq 0 ]]; then
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  BACKUP_DIR="${BACKUP_DIR:-${STATE_DIR}/pre-upgrade-${ts}}"
  backup_cmd=(bash deploy/backup.sh --project "$PROJECT" --output-dir "$BACKUP_DIR" --env-file "$ENV_FILE")
  if [[ -n "$BACKUP_PASSPHRASE_FILE" ]]; then
    backup_cmd+=(--encrypt-passphrase-file "$BACKUP_PASSPHRASE_FILE")
  fi
  echo "Creating mandatory pre-upgrade backup in ${BACKUP_DIR}..."
  "${backup_cmd[@]}"
fi

echo "Pulling target immutable image ${TARGET_IMAGE}..."
docker pull "$TARGET_IMAGE"

# Pin target digest in .env atomically.
bytemoot_env_set "$ENV_FILE" BYTEMOOT_IMAGE "$TARGET_IMAGE"

restore_previous() {
  if [[ -z "$PREVIOUS_IMAGE" ]]; then
    echo "CRITICAL: no previous BYTEMOOT_IMAGE recorded; manual operator intervention required." >&2
    return 1
  fi
  echo "ROLLING BACK to previous image ${PREVIOUS_IMAGE}..." >&2
  bytemoot_env_set "$ENV_FILE" BYTEMOOT_IMAGE "$PREVIOUS_IMAGE"
  docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d "${BYTEMOOT_SERVICES[@]}"
  bytemoot_reload_nginx
  if bytemoot_wait_web_ready "$ENV_FILE" 45; then
    bytemoot_record_release_state "$STATE_DIR" "auto-rollback" "$PREVIOUS_IMAGE" "$TARGET_IMAGE"
    echo "AUTO-ROLLBACK SUCCEEDED: restored ${PREVIOUS_IMAGE} (/healthz and /readyz OK)." >&2
  else
    echo "CRITICAL: automatic rollback health check failed; manual operator intervention required." >&2
  fi
}

if [[ "$ROLLBACK" -eq 0 ]]; then
  echo "Applying database migrations with ${TARGET_IMAGE}..."
  if ! docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py migrate --noinput; then
    echo "ERROR: database migration failed before service switch." >&2
    restore_previous
    exit 1
  fi
else
  echo "Rollback mode: preserving database schema (no reverse migrations executed)."
fi

echo "Switching services (${BYTEMOOT_SERVICES[*]}) to ${TARGET_IMAGE}..."
if ! docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d "${BYTEMOOT_SERVICES[@]}"; then
  echo "ERROR: container recreate failed." >&2
  restore_previous
  exit 1
fi
bytemoot_reload_nginx

if ! bytemoot_wait_web_ready "$ENV_FILE" 60; then
  echo "ERROR: new release failed /healthz or /readyz probe." >&2
  restore_previous
  exit 1
fi

action="upgrade"
if [[ "$ROLLBACK" -eq 1 ]]; then
  action="rollback"
fi
bytemoot_record_release_state "$STATE_DIR" "$action" "$TARGET_IMAGE" "$PREVIOUS_IMAGE"
echo "${action^^} COMPLETE: ${PROJECT} is now running ${TARGET_IMAGE} (previous: ${PREVIOUS_IMAGE})."
