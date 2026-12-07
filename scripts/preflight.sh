#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."
ENV_FILE="${1:-.env}"

command -v docker >/dev/null || { echo 'ERROR: Docker missing' >&2; exit 1; }
docker compose version >/dev/null || { echo 'ERROR: Compose plugin missing' >&2; exit 1; }
[[ -f "$ENV_FILE" ]] || { echo "ERROR: ${ENV_FILE} missing (copy .env.example or deploy/env.production.example)" >&2; exit 1; }

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

SECRETS_DIR="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_SECRETS_DIR deploy/secrets)"
for secret in db_password django_secret_key redis_password invitation_code_key invitation_email_key; do
  [[ -s "${SECRETS_DIR}/${secret}" ]] || { echo "ERROR: required secret missing or empty: ${SECRETS_DIR}/${secret}" >&2; exit 1; }
done

if [[ -n "$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_TLS_CERT_FILE)" ]]; then
  TLS_CERT="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_TLS_CERT_FILE)"
  TLS_KEY="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_TLS_KEY_FILE)"
  [[ -s "$TLS_CERT" && -s "$TLS_KEY" ]] || { echo 'ERROR: TLS certificate or key file missing' >&2; exit 1; }
fi
SETTINGS_MOD="$(bytemoot_env_get "$ENV_FILE" DJANGO_SETTINGS_MODULE "")"
TRUST_PROXY_FLAG="$(bytemoot_env_get "$ENV_FILE" DJANGO_TRUST_PROXY "")"
if [[ "$SETTINGS_MOD" == "config.settings.production" || "$TRUST_PROXY_FLAG" == "1" || -n "$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_TLS_CERT_FILE)" ]]; then
  TRUSTED_PROXIES="$(bytemoot_env_get "$ENV_FILE" DJANGO_TRUSTED_CLIENT_IP_PROXIES "")"
  [[ -n "$TRUSTED_PROXIES" ]] || {
    echo 'ERROR: DJANGO_TRUSTED_CLIENT_IP_PROXIES is required for production/proxied deployments so visitors do not share one Nginx rate-limit bucket.' >&2
    exit 1
  }
fi
if [[ -n "$(bytemoot_env_get "$ENV_FILE" GOOGLE_OAUTH_CLIENT_ID)" ]]; then
  [[ -s "${SECRETS_DIR}/google_oauth_client_secret" ]] || { echo 'ERROR: google_oauth_client_secret missing' >&2; exit 1; }
fi
if [[ -n "$(bytemoot_env_get "$ENV_FILE" GITHUB_OAUTH_CLIENT_ID)" ]]; then
  [[ -s "${SECRETS_DIR}/github_oauth_client_secret" ]] || { echo 'ERROR: github_oauth_client_secret missing' >&2; exit 1; }
fi
if [[ -n "$(bytemoot_env_get "$ENV_FILE" SMTP_HOST)" ]]; then
  [[ -s "${SECRETS_DIR}/smtp_password" ]] || { echo 'ERROR: smtp_password missing' >&2; exit 1; }
fi
if [[ -n "$(bytemoot_env_get "$ENV_FILE" R2_BUCKET)" ]]; then
  [[ -s "${SECRETS_DIR}/r2_access_key_id" && -s "${SECRETS_DIR}/r2_secret_access_key" ]] || { echo 'ERROR: R2 secret files missing' >&2; exit 1; }
fi
if [[ "$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_DB_ROLES_HARDENED "0")" == "1" ]]; then
  for role_secret in db_app_password db_migrator_password; do
    [[ -s "${SECRETS_DIR}/${role_secret}" ]] || {
      echo "ERROR: hardened DB role secret missing or empty: ${SECRETS_DIR}/${role_secret}" >&2
      exit 1
    }
  done
fi
if [[ "$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_PITR_ENABLED "0")" == "1" ]]; then
  [[ -n "$(bytemoot_env_get "$ENV_FILE" BACKUP_S3_ENDPOINT_URL)" && -n "$(bytemoot_env_get "$ENV_FILE" BACKUP_S3_BUCKET)" ]] || {
    echo 'ERROR: BACKUP_S3_ENDPOINT_URL and BACKUP_S3_BUCKET are required when BYTEMOOT_PITR_ENABLED=1.' >&2
    exit 1
  }
  for backup_secret in backup_passphrase backup_s3_access_key_id backup_s3_secret_access_key; do
    [[ -s "${SECRETS_DIR}/${backup_secret}" ]] || {
      echo "ERROR: PITR backup secret missing or empty: ${SECRETS_DIR}/${backup_secret}" >&2
      exit 1
    }
  done
fi

[[ -f manage.py && -f pyproject.toml && -f uv.lock && -f config/wsgi.py ]] || {
  echo 'BLOCKED: Django project, reviewed lockfile or WSGI entrypoint not yet implemented.' >&2
  exit 2
}
echo 'PREFLIGHT PASS: file prerequisites available. This is NOT a runtime health check.'
