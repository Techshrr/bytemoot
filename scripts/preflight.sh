#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."
command -v docker >/dev/null || { echo 'ERROR: Docker missing' >&2; exit 1; }
docker compose version >/dev/null || { echo 'ERROR: Compose plugin missing' >&2; exit 1; }
[[ -f .env ]] || { echo 'ERROR: .env missing (copy .env.example)' >&2; exit 1; }
[[ -f deploy/secrets/db_password && -f deploy/secrets/django_secret_key && -f deploy/secrets/redis_password ]] || { echo 'ERROR: local secrets missing (run scripts/init-local-secrets.sh)' >&2; exit 1; }
[[ -f deploy/secrets/invitation_code_key && -f deploy/secrets/invitation_email_key ]] || { echo 'ERROR: invitation secrets missing (run scripts/init-local-secrets.sh)' >&2; exit 1; }
[[ -f manage.py && -f pyproject.toml && -f uv.lock && -f config/wsgi.py ]] || { echo 'BLOCKED: Django project, reviewed lockfile or WSGI entrypoint not yet implemented.' >&2; exit 2; }
echo 'PREFLIGHT PASS: file prerequisites available. This is NOT a runtime health check.'
