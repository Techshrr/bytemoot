#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

usage() {
  cat >&2 <<'EOF'
Usage:
  Restore AEAD-authenticated BMENC1 backup (.tar.gz.enc) or verified plain directory into a clean target deployment:
    BYTEMOOT_RELEASE_READY=true deploy/restore.sh --approved --confirm-empty-db --backup PATH \
      [--decrypt-passphrase-file FILE] [--env-file .env] \
      [--expect-source-project PROJ] [--expect-kind KIND] [--expect-backup-id UUID] \
      [--max-backup-age-hours H | --historical-restore] \
      [--restore-media-to-r2] [--skip-start-web]
EOF
  exit 2
}

APPROVED=0
CONFIRM_EMPTY=0
BACKUP_PATH=""
DECRYPT_PASSPHRASE_FILE=""
ENV_FILE=".env"
EXPECT_SOURCE_PROJECT=""
EXPECT_KIND="full"
EXPECT_BACKUP_ID=""
MAX_BACKUP_AGE_HOURS="168"
HISTORICAL_RESTORE=0
RESTORE_MEDIA_TO_R2=0
SKIP_START_WEB=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --approved) APPROVED=1; shift ;;
    --confirm-empty-db) CONFIRM_EMPTY=1; shift ;;
    --backup) BACKUP_PATH="${2:?--backup requires a file or directory}"; shift 2 ;;
    --decrypt-passphrase-file) DECRYPT_PASSPHRASE_FILE="${2:?--decrypt-passphrase-file requires a path}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file requires a path}"; shift 2 ;;
    --expect-source-project) EXPECT_SOURCE_PROJECT="${2:?--expect-source-project requires a project}"; shift 2 ;;
    --expect-kind) EXPECT_KIND="${2:?--expect-kind requires a backup kind}"; shift 2 ;;
    --expect-backup-id) EXPECT_BACKUP_ID="${2:?--expect-backup-id requires a UUID}"; shift 2 ;;
    --max-backup-age-hours) MAX_BACKUP_AGE_HOURS="${2:?--max-backup-age-hours requires a number}"; shift 2 ;;
    --historical-restore) HISTORICAL_RESTORE=1; shift ;;
    --restore-media-to-r2) RESTORE_MEDIA_TO_R2=1; shift ;;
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

# Default expected source project to target project to prevent silent cross-environment replay.
if [[ -z "$EXPECT_SOURCE_PROJECT" ]]; then
  EXPECT_SOURCE_PROJECT="$PROJECT"
fi

umask 077
stage_dir="$(mktemp -d "${TMPDIR:-/tmp}/bytemoot-restore.XXXXXXXX")"
chmod 700 "$stage_dir"
trap 'rm -rf -- "$stage_dir"' EXIT

auth_meta_json=""

if [[ -f "$BACKUP_PATH" ]]; then
  if [[ -f "${BACKUP_PATH}.sha256" ]]; then
    echo "Checking transport SHA-256 (does not replace AEAD authentication)..."
    (cd "$(dirname "$BACKUP_PATH")" && sha256sum -c "$(basename "${BACKUP_PATH}.sha256")")
  fi
  if [[ "$BACKUP_PATH" != *.enc ]]; then
    echo "REFUSED: file backups must be BMENC1 AEAD-encrypted (.enc); refusing unauthenticated archive '${BACKUP_PATH}'." >&2
    exit 2
  fi
  [[ -n "$DECRYPT_PASSPHRASE_FILE" && -s "$DECRYPT_PASSPHRASE_FILE" ]] || {
    echo 'ERROR: --decrypt-passphrase-file is required for BMENC1 .enc backups.' >&2
    exit 2
  }

  if ! python3 -c 'import cryptography' >/dev/null 2>&1; then
    echo "Pulling immutable release image ${IMAGE} for AEAD verification..."
    docker pull "$IMAGE"
  fi

  dec_archive="${stage_dir}/authenticated-payload.tar.gz"
  decrypt_args=(
    decrypt
    --input "$BACKUP_PATH"
    --output "$dec_archive"
    --passphrase-file "$DECRYPT_PASSPHRASE_FILE"
    --expect-project "$EXPECT_SOURCE_PROJECT"
    --expect-kind "$EXPECT_KIND"
  )
  if [[ -n "$EXPECT_BACKUP_ID" ]]; then
    decrypt_args+=(--expect-backup-id "$EXPECT_BACKUP_ID")
  fi
  if [[ "$HISTORICAL_RESTORE" -eq 1 ]]; then
    echo "Authorized historical restore mode: freshness ceiling bypassed; full AEAD/identity verification still enforced."
    decrypt_args+=(--historical-restore)
  else
    decrypt_args+=(--max-age-hours "$MAX_BACKUP_AGE_HOURS")
  fi

  echo "Authenticating and decrypting full BMENC1 AES-256-GCM archive before extraction..."
  auth_meta_json="$(bytemoot_run_backup_crypto "$ENV_FILE" "${decrypt_args[@]}")"
  echo "AEAD authentication succeeded: ${auth_meta_json}"

  bundle_dir="${stage_dir}/bundle"
  mkdir -p "$bundle_dir"
  chmod 700 "$bundle_dir"
  echo "Validating tar members (anti-traversal / no symlinks) and extracting..."
  bytemoot_run_backup_crypto "$ENV_FILE" safe-extract \
    --archive "$dec_archive" \
    --dest-dir "$bundle_dir" >/dev/null
  rm -f "$dec_archive"
else
  bundle_dir="$BACKUP_PATH"
fi

[[ -f "${bundle_dir}/database.dump" && -f "${bundle_dir}/SHA256SUMS" ]] || {
  echo 'ERROR: backup bundle missing database.dump or SHA256SUMS.' >&2
  exit 2
}
echo "Verifying inner backup bundle SHA256SUMS..."
(cd "$bundle_dir" && sha256sum -c SHA256SUMS)

if [[ -n "$auth_meta_json" && -f "${bundle_dir}/backup-metadata.json" ]]; then
  echo "Cross-checking authenticated AEAD header identity against backup-metadata.json..."
  python3 - "$auth_meta_json" "${bundle_dir}/backup-metadata.json" <<'PY'
import json, sys
from pathlib import Path
auth = json.loads(sys.argv[1])["metadata"]
inner = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
for key in ("backup_id", "project", "backup_kind", "created_at_utc"):
    if auth.get(key) != inner.get(key):
        raise SystemExit(
            f"Metadata mismatch for {key}: AEAD header={auth.get(key)!r}, inner={inner.get(key)!r}"
        )
print(f"Verified backup identity: backup_id={auth['backup_id']} project={auth['project']} created_at={auth['created_at_utc']}")
PY
fi

echo "Pulling immutable release image ${IMAGE}..."
docker pull "$IMAGE"

echo "Starting PostgreSQL and Redis for project ${PROJECT}..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d postgres redis
bytemoot_wait_db_redis 90

pg_cid="$(docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" ps -q postgres)"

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

if [[ "$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_DB_ROLES_HARDENED "0")" == "1" ]]; then
  bash deploy/pg-harden-roles.sh --env-file "$ENV_FILE"
fi

echo "Checking migration consistency with ${IMAGE}..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py migrate --check

target_r2_bucket="$(bytemoot_env_get "$ENV_FILE" R2_BUCKET "")"
if [[ -d "${bundle_dir}/media" ]]; then
  if [[ -z "$target_r2_bucket" ]]; then
    echo "Restoring local media objects into private_media volume..."
    tar -C "${bundle_dir}/media" -cf - . \
      | docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm -T --no-deps web tar -C /app/private/media -xf -
  elif [[ "$RESTORE_MEDIA_TO_R2" -eq 1 ]]; then
    echo "Restoring media objects from backup bundle into target R2 bucket '${target_r2_bucket}'..."
    tar -C "${bundle_dir}/media" -cf - . \
      | docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm -T --no-deps web tar -C /app/private/media -xf -
    docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm \
      -e MEDIA_STORAGE_BACKEND=apps.media.storage.PrivateLocalStorage \
      web python manage.py copy_media_objects --apply
  else
    echo "Note: R2_BUCKET='${target_r2_bucket}' is configured; verifying existing R2 objects (pass --restore-media-to-r2 to hydrate a fresh R2 bucket from the backup bundle)."
  fi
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
