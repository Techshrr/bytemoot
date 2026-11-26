#!/usr/bin/env bash
# Shared Compose, environment, and safety helpers for ByteMoot operational scripts.
# Sourced by deploy/install.sh, deploy/upgrade.sh, deploy/backup.sh, deploy/restore.sh.

BYTEMOOT_DIGEST_REGEX='^ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$'
BYTEMOOT_PROJECT_REGEX='^bytemoot-(prod|staging|drill)(-[a-z0-9]+)*$'

bytemoot_env_get() {
  local env_file="$1"
  local key="$2"
  local default_value="${3:-}"
  local raw
  raw="$(awk -F= -v k="$key" '
    /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
    {
      name = $1
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", name)
      if (name == k) {
        val = substr($0, index($0, "=") + 1)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", val)
        sub(/^"/, "", val); sub(/"$/, "", val)
        sub(/^'\''/, "", val); sub(/'\''$/, "", val)
        found = val
      }
    }
    END { if (found != "") print found }
  ' "$env_file")"
  if [[ -n "$raw" ]]; then
    printf '%s' "$raw"
  else
    printf '%s' "$default_value"
  fi
}

bytemoot_env_set() {
  local env_file="$1"
  local key="$2"
  local value="$3"
  local tmp
  tmp="$(mktemp "${env_file}.tmp.XXXXXXXX")"
  chmod 600 "$tmp"
  awk -F= -v k="$key" -v v="$value" '
    BEGIN { updated = 0 }
    {
      name = $1
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", name)
      if (!updated && name == k) {
        print k "=" v
        updated = 1
      } else {
        print $0
      }
    }
    END { if (!updated) print k "=" v }
  ' "$env_file" > "$tmp"
  mv -f "$tmp" "$env_file"
}

bytemoot_validate_digest() {
  local image="$1"
  if [[ ! "$image" =~ $BYTEMOOT_DIGEST_REGEX ]]; then
    echo "REFUSED: image must be an immutable GHCR SHA256 digest (ghcr.io/<owner>/<repo>@sha256:<64-hex>): got '$image'" >&2
    return 2
  fi
}

bytemoot_validate_project() {
  local project="$1"
  if [[ ! "$project" =~ $BYTEMOOT_PROJECT_REGEX ]]; then
    echo "REFUSED: unsupported COMPOSE_PROJECT_NAME '$project' (expected bytemoot-prod, bytemoot-staging, or bytemoot-drill)." >&2
    return 2
  fi
}

bytemoot_build_compose_args() {
  local env_file="$1"
  BYTEMOOT_COMPOSE_ARGS=(--env-file "$env_file" -f compose.yaml -f compose.prod.yaml)
  BYTEMOOT_SERVICES=(web notification-worker nginx)
  if [[ -n "$(bytemoot_env_get "$env_file" BYTEMOOT_TLS_CERT_FILE)" ]]; then
    BYTEMOOT_COMPOSE_ARGS+=(-f compose.tls.yaml)
  fi
  if [[ -n "$(bytemoot_env_get "$env_file" GOOGLE_OAUTH_CLIENT_ID)" ]]; then
    BYTEMOOT_COMPOSE_ARGS+=(-f compose.oauth.google.yaml)
  fi
  if [[ -n "$(bytemoot_env_get "$env_file" GITHUB_OAUTH_CLIENT_ID)" ]]; then
    BYTEMOOT_COMPOSE_ARGS+=(-f compose.oauth.github.yaml)
  fi
  if [[ -n "$(bytemoot_env_get "$env_file" SMTP_HOST)" ]]; then
    BYTEMOOT_COMPOSE_ARGS+=(-f compose.mail.yaml)
    BYTEMOOT_SERVICES+=(mail-worker)
  fi
  if [[ -n "$(bytemoot_env_get "$env_file" R2_BUCKET)" ]]; then
    BYTEMOOT_COMPOSE_ARGS+=(-f compose.media.r2.yaml)
  fi
}

bytemoot_wait_db_redis() {
  local timeout="${1:-60}"
  local elapsed=0
  while (( elapsed < timeout )); do
    local pg_cid rd_cid pg_status rd_status
    pg_cid="$(docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" ps -q postgres 2>/dev/null || true)"
    rd_cid="$(docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" ps -q redis 2>/dev/null || true)"
    pg_status="$(docker inspect -f '{{.State.Health.Status}}' "$pg_cid" 2>/dev/null || echo starting)"
    rd_status="$(docker inspect -f '{{.State.Health.Status}}' "$rd_cid" 2>/dev/null || echo starting)"
    if [[ "$pg_status" == "healthy" && "$rd_status" == "healthy" ]]; then
      return 0
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo "ERROR: postgres/redis did not become healthy within ${timeout}s." >&2
  return 1
}

bytemoot_wait_web_ready() {
  local env_file="$1"
  local timeout="${2:-45}"
  local host
  host="$(bytemoot_env_get "$env_file" DJANGO_ALLOWED_HOSTS "localhost" | cut -d',' -f1)"
  local elapsed=0
  while (( elapsed < timeout )); do
    if docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" exec -T web python - "$host" <<'PY' >/dev/null 2>&1
import json, sys, urllib.request
host = sys.argv[1]
for path in ("/healthz", "/readyz"):
    req = urllib.request.Request(
        f"http://127.0.0.1:8000{path}",
        headers={"Host": host, "X-Forwarded-Proto": "https"},
    )
    with urllib.request.urlopen(req, timeout=3) as resp:
        assert resp.status == 200
        assert json.loads(resp.read().decode()) == {"status": "ok"}
PY
    then
      return 0
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo "ERROR: web /healthz and /readyz failed to become ready within ${timeout}s." >&2
  return 1
}

bytemoot_reload_nginx() {
  local nginx_cid
  nginx_cid="$(docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" ps -q nginx 2>/dev/null || true)"
  if [[ -n "$nginx_cid" ]]; then
    docker exec "$nginx_cid" nginx -s reload >/dev/null
  fi
}

bytemoot_record_release_state() {
  local state_dir="$1"
  local action="$2"
  local image="$3"
  local previous="${4:-}"
  mkdir -p "$state_dir"
  chmod 700 "$state_dir"
  printf '%s action=%s image=%s previous=%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$action" "$image" "$previous" \
    >> "${state_dir}/release-history.log"
}
