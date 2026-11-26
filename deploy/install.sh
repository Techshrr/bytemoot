#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

APPROVED=0
ENV_FILE=".env"
STATE_DIR="${BYTEMOOT_STATE_DIR:-./private/release-state}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --approved) APPROVED=1; shift ;;
    --env-file) ENV_FILE="${2:?--env-file requires a path}"; shift 2 ;;
    --state-dir) STATE_DIR="${2:?--state-dir requires a path}"; shift 2 ;;
    *) echo "Usage: BYTEMOOT_RELEASE_READY=true deploy/install.sh --approved [--env-file .env] [--state-dir DIR]" >&2; exit 2 ;;
  esac
done

if [[ "$APPROVED" -ne 1 ]]; then
  echo 'REFUSED: owner approval required (--approved) and BYTEMOOT_RELEASE_READY=true. Nothing changed.' >&2
  exit 2
fi
if [[ "${BYTEMOOT_RELEASE_READY:-}" != 'true' ]]; then
  echo 'REFUSED: release readiness gate closed (set BYTEMOOT_RELEASE_READY=true after owner approval).' >&2
  exit 2
fi

bash scripts/preflight.sh "$ENV_FILE"

IMAGE="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_IMAGE)"
PROJECT="$(bytemoot_env_get "$ENV_FILE" COMPOSE_PROJECT_NAME)"
bytemoot_validate_digest "$IMAGE"
bytemoot_validate_project "$PROJECT"

# Non-destructive guard: refuse to run first-time install over an existing deployment.
existing_pg="$(docker ps -a --quiet --filter "label=com.docker.compose.project=${PROJECT}" --filter 'label=com.docker.compose.service=postgres')"
if [[ -n "$existing_pg" ]]; then
  echo "REFUSED: PostgreSQL container already exists for project '${PROJECT}'. Use deploy/upgrade.sh instead." >&2
  exit 2
fi

bytemoot_build_compose_args "$ENV_FILE"
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" config --quiet

echo "Pulling immutable release image ${IMAGE}..."
docker pull "$IMAGE"

echo "Starting PostgreSQL and Redis for project ${PROJECT}..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d postgres redis
bytemoot_wait_db_redis 90

echo "Applying database migrations..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py migrate --noinput

echo "Verifying container deployment settings and local media write..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py check --deploy
if [[ -z "$(bytemoot_env_get "$ENV_FILE" R2_BUCKET)" ]]; then
  docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py check_local_media_write
fi

echo "Starting application services (${BYTEMOOT_SERVICES[*]})..."
docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" up -d "${BYTEMOOT_SERVICES[@]}"
bytemoot_wait_web_ready "$ENV_FILE" 60
bytemoot_reload_nginx

bytemoot_record_release_state "$STATE_DIR" "install" "$IMAGE" ""
echo "INSTALL COMPLETE: ${PROJECT} is running immutable image ${IMAGE} (/healthz and /readyz OK)."
