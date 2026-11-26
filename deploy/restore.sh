#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

usage() {
  cat >&2 <<'EOF'
Usage:
  Restore verified backup bundle (encrypted .tar.gz.enc or plain directory) into a clean target deployment:
    BYTEMOOT_RELEASE_READY=true deploy/restore.sh --approved --confirm-empty-db --backup PATH [--decrypt-passphrase-file FILE] [--env-file .env] [--skip-start-web]
EOF
  exit 2
}

APPROVED=0
CONFIRM_EMPTY=0
BACKUP_PATH=""
DECRYPT_PASSPHRASE_FILE=""
ENV_FILE=".env"
SKIP_START_WEB=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --approved) APPROVED=1; shift ;;
    --confirm-empty-db) CONFIRM_EMPTY=1; shift ;;
    --backup) BACKUP_PATH="${2:?--backup requires a file or directory}"; shift 2 ;;
    --decrypt-passphrase-file) DECRYPT_PASSPHRASE_FILE="${2:?--decrypt-passphrase-file requires a path}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file requires a path}"; shift 2 ;;
    --skip-start-web) SKIP_START_WEB=1; shift ;;
    *) usage ;;
  esac
done

if [[ "$APPROVED" -ne 1 || "$CONFIRM_EMPTY" -ne 1 || -z "$BACKUP_PATH" ]]; then
  echo 'REFUSED: --approved, --confirm-empty-db, and --backup PATH are required.' >&2
  usage
fi
if [[ "${BYTEMOOT_RELEASE_READY:-}" != 'true' ]]; then
  echo 'REFUSED: release readiness gate closed (set BYTEMOOT_RELEASE_READY=true).' >&2
  exit 2
fi
[[ -e "$BACKUP_PATH" ]] || { echo "ERROR: backup path not found: ${BACKUP_PATH}" >&2; exit 2; }

START_EPOCH="$(date +%s)"
bash scripts/preflight.sh "$ENV_FILE"

IMAGE="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_IMAGE)"
PROJECT="$(bytemoot_env_get "$ENV_FILE" COMPOSE_PROJECT_NAME)"
bytemoot_validate_digest "$IMAGE"
bytemoot_validate_project "$PROJECT"
bytemoot_build_compose_args "$ENV_FILE"

umask 077
stage_dir="$(mktemp -d "${TMPDIR:-/tmp}/bytemoot-restore.XXXXXXXX")"
trap 'rm -rf -- "$stage_dir"' EXIT

if [[ -f "$BACKUP_PATH" ]]; then
  if [[ -f "${BACKUP_PATH}.sha256" ]]; then
    echo "Verifying encrypted archive SHA-256..."
    (cd "$(dirname "$BACKUP_PATH")" && sha256sum -c "$(basename "${BACKUP_PATH}.sha256")")
  fi
  if [[ "$BACKUP_PATH" == *.enc ]]; then
    [[ -n "$DECRYPT_PASSPHRASE_FILE" && -s "$DECRYPT_PASSPHRASE_FILE" ]] || {
      echo 'ERROR: --decrypt-passphrase-file is required for .enc backups.' >&2
      exit 2
    }
    echo "Decrypting backup bundle..."
    openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
      -pass "file:${DECRYPT_PASSPHRASE_FILE}" -in "$BACKUP_PATH" | tar -C "$stage_dir" -xzf -
  else
    tar -C "$stage_dir" -xzf "$BACKUP_PATH"
  fi
  bundle_dir="$stage_dir"
else
  bundle_dir="$BACKUP_PATH"
fi

[[ -f "${bundle_dir}/database.dump" && -f "${bundle_dir}/SHA256SUMS" ]] || {
  echo 'ERROR: backup bundle missing database.dump or SHA256SUMS.' >&2
  exit 2
}
echo "Verifying inner backup bundle SHA256SUMS..."
(cd "$bundle_dir" && sha256sum -c SHA256SUMS)

echo "Pulling immutable release image ${IMAGE}..."
docker pull "$IMAGE"

echo "Starting PostgreSQL and Redis for project ${PROJECT}..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d postgres redis
bytemoot_wait_db_redis 90

pg_cid="$(docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" ps -q postgres)"

# Refuse to overwrite a populated ByteMoot database automatically.
existing_users="$(docker exec --user postgres "$pg_cid" sh -ec '
  psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -tAc "SELECT count(*) FROM accounts_user" 2>/dev/null || echo 0
' | tr -d '[:space:]')"
if [[ "$existing_users" != "0" ]]; then
  echo "REFUSED: target database already contains ${existing_users} user row(s). Restore only into a clean empty database." >&2
  exit 2
fi

echo "Restoring PostgreSQL custom archive into ${PROJECT}..."
docker exec -i --user postgres "$pg_cid" sh -ec '
  exec pg_restore --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --clean --if-exists --no-owner --no-privileges --exit-on-error
' < "${bundle_dir}/database.dump"

echo "Checking migration consistency with ${IMAGE}..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py migrate --check

if [[ -d "${bundle_dir}/media" ]] && [[ -z "$(bytemoot_env_get "$ENV_FILE" R2_BUCKET)" ]]; then
  echo "Restoring local media objects into private_media volume..."
  tar -C "${bundle_dir}/media" -cf - . \
    | docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm -T --no-deps web tar -C /app/private/media -xf -
fi

echo "Verifying active media objects against restored PostgreSQL..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py verify_media_objects

if [[ "$SKIP_START_WEB" -eq 0 ]]; then
  echo "Starting application services (${BYTEMOOT_SERVICES[*]})..."
  docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d "${BYTEMOOT_SERVICES[@]}"
  bytemoot_wait_web_ready "$ENV_FILE" 60
  bytemoot_reload_nginx
fi

END_EPOCH="$(date +%s)"
RTO_SECONDS=$((END_EPOCH - START_EPOCH))
echo "RESTORE COMPLETE: ${PROJECT} restored and verified in ${RTO_SECONDS}s (RTO=${RTO_SECONDS}s)."
