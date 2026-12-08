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
  if [[ "$(bytemoot_env_get "$env_file" BYTEMOOT_PITR_ENABLED "0")" == "1" ]]; then
    BYTEMOOT_COMPOSE_ARGS+=(-f compose.pitr.yaml)
    BYTEMOOT_SERVICES+=(wal-archiver)
  fi
  if [[ "$(bytemoot_env_get "$env_file" BYTEMOOT_DB_ROLES_HARDENED "0")" == "1" ]]; then
    BYTEMOOT_COMPOSE_ARGS+=(-f compose.db-roles.yaml)
  fi
}

bytemoot_run_migrate() {
  local env_file="$1"
  if [[ "$(bytemoot_env_get "$env_file" BYTEMOOT_DB_ROLES_HARDENED "0")" == "1" ]]; then
    bash deploy/pg-harden-roles.sh --env-file "$env_file"
    docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm migrator python manage.py migrate --noinput
    bash deploy/pg-harden-roles.sh --env-file "$env_file"
  else
    docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" run --rm web python manage.py migrate --noinput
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

bytemoot_abspath() {
  python3 -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "$1"
}

bytemoot_run_backup_crypto() {
  local env_file="$1"
  shift
  local repo_root
  repo_root="$(pwd)"
  local script_path="${repo_root}/deploy/backup-crypto.py"

  if python3 -c 'import cryptography' >/dev/null 2>&1; then
    python3 "$script_path" "$@"
    return $?
  fi

  local crypto_image="${BYTEMOOT_CRYPTO_IMAGE:-}"
  if [[ -z "$crypto_image" && -f "$env_file" ]]; then
    crypto_image="$(bytemoot_env_get "$env_file" BYTEMOOT_IMAGE "")"
  fi
  if [[ -z "$crypto_image" ]]; then
    echo "ERROR: host python3 lacks 'cryptography' and no BYTEMOOT_IMAGE is available to run deploy/backup-crypto.py." >&2
    return 2
  fi

  local docker_mounts=(-v "${script_path}:/opt/bytemoot-crypto/backup-crypto.py:ro")
  local -A mounted_dirs=()
  local -a container_args=()
  local prev=""
  local arg abs_arg parent
  for arg in "$@"; do
    case "$prev" in
      --passphrase-file)
        abs_arg="$(bytemoot_abspath "$arg")"
        docker_mounts+=(-v "${abs_arg}:${abs_arg}:ro")
        container_args+=("$abs_arg")
        ;;
      --input|--output|--archive|--dest-dir)
        abs_arg="$(bytemoot_abspath "$arg")"
        if [[ "$prev" == "--dest-dir" ]]; then
          mkdir -p "$abs_arg"
          parent="$abs_arg"
        else
          parent="$(dirname "$abs_arg")"
          mkdir -p "$parent"
        fi
        if [[ -z "${mounted_dirs[$parent]:-}" ]]; then
          docker_mounts+=(-v "${parent}:${parent}")
          mounted_dirs["$parent"]=1
        fi
        container_args+=("$abs_arg")
        ;;
      *)
        container_args+=("$arg")
        ;;
    esac
    prev="$arg"
  done

  docker run --rm --network none --user "$(id -u):$(id -g)" \
    "${docker_mounts[@]}" \
    "$crypto_image" \
    python /opt/bytemoot-crypto/backup-crypto.py "${container_args[@]}"
}

bytemoot_run_offsite_backup() {
  local env_file="$1"
  shift
  local repo_root
  repo_root="$(pwd)"
  local script_path="${repo_root}/deploy/offsite-backup.py"

  if python3 -c 'import boto3' >/dev/null 2>&1; then
    python3 "$script_path" "$@"
    return $?
  fi

  local image="${BYTEMOOT_CRYPTO_IMAGE:-}"
  if [[ -z "$image" && -f "$env_file" ]]; then
    image="$(bytemoot_env_get "$env_file" BYTEMOOT_IMAGE "")"
  fi
  if [[ -z "$image" ]]; then
    echo "ERROR: host python3 lacks 'boto3' and no BYTEMOOT_IMAGE is available to run deploy/offsite-backup.py." >&2
    return 2
  fi

  local docker_mounts=(-v "${script_path}:/opt/bytemoot-crypto/offsite-backup.py:ro")
  local docker_envs=()
  local -A mounted_dirs=()
  local -a container_args=()
  local prev=""
  local arg abs_arg parent
  for arg in "$@"; do
    case "$prev" in
      --file)
        abs_arg="$(bytemoot_abspath "$arg")"
        parent="$(dirname "$abs_arg")"
        mkdir -p "$parent"
        if [[ -z "${mounted_dirs[$parent]:-}" ]]; then
          docker_mounts+=(-v "${parent}:${parent}")
          mounted_dirs["$parent"]=1
        fi
        container_args+=("$abs_arg")
        ;;
      *)
        container_args+=("$arg")
        ;;
    esac
    prev="$arg"
  done

  local var val
  for var in BACKUP_S3_ACCESS_KEY_ID_FILE BACKUP_S3_SECRET_ACCESS_KEY_FILE; do
    val="${!var:-}"
    if [[ -n "$val" ]]; then
      abs_arg="$(bytemoot_abspath "$val")"
      docker_mounts+=(-v "${abs_arg}:${abs_arg}:ro")
      docker_envs+=(-e "${var}=${abs_arg}")
    fi
  done
  for var in BACKUP_S3_REGION BACKUP_S3_ENDPOINT_URL BACKUP_S3_BUCKET BACKUP_S3_ACCESS_KEY_ID BACKUP_S3_SECRET_ACCESS_KEY; do
    if [[ -n "${!var:-}" ]]; then
      docker_envs+=(-e "$var")
    fi
  done

  local net_args=()
  if [[ -n "${BYTEMOOT_OFFSITE_NETWORK:-}" ]]; then
    net_args=(--network "${BYTEMOOT_OFFSITE_NETWORK}")
  fi

  docker run --rm "${net_args[@]}" --user "$(id -u):$(id -g)" \
    "${docker_mounts[@]}" "${docker_envs[@]}" \
    "$image" \
    python /opt/bytemoot-crypto/offsite-backup.py "${container_args[@]}"
}
