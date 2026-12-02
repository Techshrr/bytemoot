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
INCLUDE_MEDIA=0
ALLOW_UNENCRYPTED_PREBACKUP=0
STATE_DIR="${BYTEMOOT_STATE_DIR:-./private/release-state}"

usage() {
  cat >&2 <<'EOF'
Usage:
  Upgrade (production requires --encrypt-passphrase-file for verified BMENC1 pre-upgrade backup):
    BYTEMOOT_RELEASE_READY=true deploy/upgrade.sh --approved --image ghcr.io/<repo>@sha256:<digest> \
      [--env-file .env] [--backup-dir DIR] [--encrypt-passphrase-file FILE] [--include-media] \
      [--allow-unencrypted-prebackup]
  Application-image rollback (forward-compatible schema ONLY; NOT a database rollback for destructive migrations):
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
    --include-media) INCLUDE_MEDIA=1; shift ;;
    --allow-unencrypted-prebackup) ALLOW_UNENCRYPTED_PREBACKUP=1; shift ;;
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

if [[ "$ROLLBACK" -eq 0 && "$PROJECT" == bytemoot-prod* && -z "$BACKUP_PASSPHRASE_FILE" && "$ALLOW_UNENCRYPTED_PREBACKUP" -ne 1 ]]; then
  echo 'REFUSED: production upgrades require --encrypt-passphrase-file so the mandatory pre-upgrade backup is BMENC1 AEAD-encrypted.' >&2
  exit 2
fi

bytemoot_build_compose_args "$ENV_FILE"
bytemoot_wait_db_redis 30

verify_app_smoke() {
  local host
  host="$(bytemoot_env_get "$ENV_FILE" DJANGO_ALLOWED_HOSTS "localhost" | cut -d',' -f1)"
  echo "Verifying migration compatibility and live business routes (/, /nodes, core tables)..."
  docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" exec -T web python manage.py migrate --check
  docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" exec -T web python - "$host" <<'PY'
import sys, urllib.request
host = sys.argv[1]
for path in ("/", "/nodes"):
    req = urllib.request.Request(
        f"http://127.0.0.1:8000{path}",
        headers={"Host": host, "X-Forwarded-Proto": "https"},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200, f"Unexpected status {resp.status} for {path}"
        body = resp.read().decode("utf-8", errors="replace")
        assert "<html" in body.lower() and "bytemoot" in body.lower()
PY
  docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" exec -T web python manage.py shell -c \
    "from apps.accounts.models import User; from apps.discussions.models import Topic; from apps.siteconfig.models import RegistrationPolicy; assert RegistrationPolicy.objects.filter(pk=1).exists(); User.objects.count(); Topic.objects.count()"
}

# Mandatory pre-upgrade verified backup before pulling/migrating (skipped only on explicit rollback).
if [[ "$ROLLBACK" -eq 0 ]]; then
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  BACKUP_DIR="${BACKUP_DIR:-${STATE_DIR}/pre-upgrade-${ts}}"
  backup_cmd=(bash deploy/backup.sh --project "$PROJECT" --output-dir "$BACKUP_DIR" --env-file "$ENV_FILE")
  if [[ "$INCLUDE_MEDIA" -eq 1 ]]; then
    backup_cmd+=(--include-media)
  fi
  if [[ -n "$BACKUP_PASSPHRASE_FILE" ]]; then
    backup_cmd+=(--encrypt-passphrase-file "$BACKUP_PASSPHRASE_FILE")
  fi
  echo "Creating mandatory pre-upgrade backup in ${BACKUP_DIR}..."
  "${backup_cmd[@]}"
fi

before_migrations="$(docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" exec -T web python manage.py showmigrations --plan 2>/dev/null | grep '\[X\]' || true)"

echo "Pulling target immutable image ${TARGET_IMAGE}..."
docker pull "$TARGET_IMAGE"

bytemoot_env_set "$ENV_FILE" BYTEMOOT_IMAGE "$TARGET_IMAGE"

restore_previous() {
  local reason="$1"
  if [[ -z "$PREVIOUS_IMAGE" ]]; then
    echo "CRITICAL: no previous BYTEMOOT_IMAGE recorded; manual operator intervention required." >&2
    return 1
  fi
  echo "ROLLING BACK application containers to previous image ${PREVIOUS_IMAGE} (reason: ${reason})..." >&2
  echo "NOTE: Switching container images is NOT a database rollback if schema migrations were already committed." >&2
  bytemoot_env_set "$ENV_FILE" BYTEMOOT_IMAGE "$PREVIOUS_IMAGE"
  docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d "${BYTEMOOT_SERVICES[@]}"
  bytemoot_reload_nginx
  if bytemoot_wait_web_ready "$ENV_FILE" 45 && verify_app_smoke; then
    bytemoot_record_release_state "$STATE_DIR" "auto-rollback" "$PREVIOUS_IMAGE" "$TARGET_IMAGE"
    echo "AUTO-ROLLBACK SUCCEEDED: restored ${PREVIOUS_IMAGE} (/healthz, /readyz, schema check, and core routes verified)." >&2
  else
    echo "CRITICAL: automatic rollback verification FAILED (schema may be incompatible with ${PREVIOUS_IMAGE})." >&2
    echo "Restore database from pre-upgrade backup '${BACKUP_DIR}' using deploy/restore.sh." >&2
    bytemoot_record_release_state "$STATE_DIR" "auto-rollback-failed" "$PREVIOUS_IMAGE" "$TARGET_IMAGE"
    return 1
  fi
}

if [[ "$ROLLBACK" -eq 0 ]]; then
  echo "Applying database migrations with ${TARGET_IMAGE}..."
  if ! docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py migrate --noinput; then
    echo "ERROR: database migration failed before service switch." >&2
    after_migrations="$(docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py showmigrations --plan 2>/dev/null | grep '\[X\]' || true)"
    if [[ "$before_migrations" != "$after_migrations" ]]; then
      echo "CRITICAL: partial database migrations were committed before the failure!" >&2
      echo "Image rollback alone does NOT undo committed PostgreSQL schema changes; verifying previous image compatibility..." >&2
    fi
    restore_previous "migration-failure" || true
    exit 1
  fi
else
  echo "Application rollback mode: preserving database schema (no reverse migrations executed; destructive schema changes require database restore from backup)."
fi

echo "Switching services (${BYTEMOOT_SERVICES[*]}) to ${TARGET_IMAGE}..."
if ! docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d "${BYTEMOOT_SERVICES[@]}"; then
  echo "ERROR: container recreate failed." >&2
  restore_previous "container-switch-failure" || true
  exit 1
fi
bytemoot_reload_nginx

if ! bytemoot_wait_web_ready "$ENV_FILE" 60 || ! verify_app_smoke; then
  echo "ERROR: new release failed readiness or business-route smoke check." >&2
  restore_previous "readiness-or-smoke-failure" || true
  exit 1
fi

action="upgrade"
if [[ "$ROLLBACK" -eq 1 ]]; then
  action="rollback"
fi
bytemoot_record_release_state "$STATE_DIR" "$action" "$TARGET_IMAGE" "$PREVIOUS_IMAGE"
echo "${action^^} COMPLETE: ${PROJECT} is now running ${TARGET_IMAGE} (previous: ${PREVIOUS_IMAGE})."
