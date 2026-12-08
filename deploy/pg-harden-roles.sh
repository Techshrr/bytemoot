#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."

# Idempotent PostgreSQL separation-of-duties provisioner for ByteMoot.
# Enforces 4-role separation:
#   1. bytemoot_schema_owner (NOLOGIN): owns schema public, tables, sequences, and functions.
#   2. bytemoot_migrator (LOGIN, member of schema owner): used only for migrations.
#   3. bytemoot_app (LOGIN, NOINHERIT): Web/Worker runtime role, no DDL, append-only DML on logs.
#   4. bytemoot_audit_maintenance (NOLOGIN) + optional bytemoot_audit_operator (LOGIN):
#      sole role authorized for controlled audit archival with SET LOCAL bytemoot.allow_audit_maintenance = 'on'.
# Never logs or prints database passwords.

# shellcheck source=deploy/_common.sh
source deploy/_common.sh

ENV_FILE=".env"
SECRETS_DIR=""
CONTAINER_ID=""
DB_NAME=""
PG_SUPERUSER=""
SCHEMA_OWNER_ROLE="bytemoot_schema_owner"
MIGRATOR_ROLE=""
APP_ROLE=""
AUDIT_MAINT_ROLE="bytemoot_audit_maintenance"
AUDIT_OP_ROLE=""

usage() {
  cat >&2 <<'EOF'
Usage:
  deploy/pg-harden-roles.sh [--env-file .env] [--secrets-dir DIR] [--container ID]
                            [--db-name bytemoot] [--superuser bytemoot]
                            [--app-user bytemoot_app] [--migrator-user bytemoot_migrator]
                            [--audit-operator-user bytemoot_audit_operator]
EOF
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="${2:?--env-file requires a path}"; shift 2 ;;
    --secrets-dir) SECRETS_DIR="${2:?--secrets-dir requires a path}"; shift 2 ;;
    --container) CONTAINER_ID="${2:?--container requires an ID}"; shift 2 ;;
    --db-name) DB_NAME="${2:?--db-name requires a value}"; shift 2 ;;
    --superuser) PG_SUPERUSER="${2:?--superuser requires a value}"; shift 2 ;;
    --app-user) APP_ROLE="${2:?--app-user requires a value}"; shift 2 ;;
    --migrator-user) MIGRATOR_ROLE="${2:?--migrator-user requires a value}"; shift 2 ;;
    --audit-operator-user) AUDIT_OP_ROLE="${2:?--audit-operator-user requires a value}"; shift 2 ;;
    *) usage ;;
  esac
done

if [[ -f "$ENV_FILE" ]]; then
  [[ -n "$SECRETS_DIR" ]] || SECRETS_DIR="$(bytemoot_env_get "$ENV_FILE" BYTEMOOT_SECRETS_DIR deploy/secrets)"
  [[ -n "$DB_NAME" ]] || DB_NAME="$(bytemoot_env_get "$ENV_FILE" POSTGRES_DB bytemoot)"
  [[ -n "$PG_SUPERUSER" ]] || PG_SUPERUSER="$(bytemoot_env_get "$ENV_FILE" POSTGRES_USER bytemoot)"
  [[ -n "$APP_ROLE" ]] || APP_ROLE="$(bytemoot_env_get "$ENV_FILE" DB_APP_USER bytemoot_app)"
  [[ -n "$MIGRATOR_ROLE" ]] || MIGRATOR_ROLE="$(bytemoot_env_get "$ENV_FILE" DB_MIGRATOR_USER bytemoot_migrator)"
  [[ -n "$AUDIT_OP_ROLE" ]] || AUDIT_OP_ROLE="$(bytemoot_env_get "$ENV_FILE" DB_AUDIT_OPERATOR_USER bytemoot_audit_operator)"
fi

SECRETS_DIR="${SECRETS_DIR:-deploy/secrets}"
DB_NAME="${DB_NAME:-bytemoot}"
PG_SUPERUSER="${PG_SUPERUSER:-bytemoot}"
APP_ROLE="${APP_ROLE:-bytemoot_app}"
MIGRATOR_ROLE="${MIGRATOR_ROLE:-bytemoot_migrator}"
AUDIT_OP_ROLE="${AUDIT_OP_ROLE:-bytemoot_audit_operator}"

if [[ -z "$CONTAINER_ID" ]]; then
  if [[ -f "$ENV_FILE" ]]; then
    bytemoot_build_compose_args "$ENV_FILE"
    CONTAINER_ID="$(docker compose "${BYTEMOOT_COMPOSE_ARGS[@]}" ps -q postgres 2>/dev/null || true)"
  fi
  if [[ -z "$CONTAINER_ID" ]]; then
    PROJECT="$(bytemoot_env_get "$ENV_FILE" COMPOSE_PROJECT_NAME bytemoot 2>/dev/null || echo bytemoot)"
    CONTAINER_ID="$(docker ps -q --filter "label=com.docker.compose.project=${PROJECT}" --filter 'label=com.docker.compose.service=postgres' | head -n1)"
  fi
fi

[[ -n "$CONTAINER_ID" ]] || {
  echo "ERROR: could not find running PostgreSQL container." >&2
  exit 1
}

PYTHON_BIN="${PYTHON_BIN:-python3}"
command -v "$PYTHON_BIN" >/dev/null 2>&1 || {
  echo "ERROR: ${PYTHON_BIN} is required to derive SCRAM-SHA-256 verifiers without passing passwords via SQL or argv." >&2
  exit 1
}

for req_secret in "${SECRETS_DIR}/db_app_password" "${SECRETS_DIR}/db_migrator_password"; do
  [[ -s "$req_secret" ]] || {
    echo "ERROR: required secret file missing or empty: ${req_secret}" >&2
    exit 1
  }
done

AUDIT_SECRET_PATH=""
if [[ -s "${SECRETS_DIR}/db_audit_password" ]]; then
  AUDIT_SECRET_PATH="${SECRETS_DIR}/db_audit_password"
fi

if [[ "$APP_ROLE" == "$PG_SUPERUSER" || "$MIGRATOR_ROLE" == "$PG_SUPERUSER" || "$APP_ROLE" == "$MIGRATOR_ROLE" ]]; then
  echo "REFUSED: DB_APP_USER, DB_MIGRATOR_USER, and POSTGRES_USER must be distinct roles." >&2
  exit 2
fi

echo "Hardening PostgreSQL roles and least-privilege grants on database '${DB_NAME}'..."

{
"$PYTHON_BIN" - "${SECRETS_DIR}/db_app_password" "${SECRETS_DIR}/db_migrator_password" "$AUDIT_SECRET_PATH" <<'PY'
import base64
import hashlib
import hmac
import secrets
import sys
import unicodedata


def build_scram_sha256_verifier(secret_path: str, iterations: int = 4096) -> str:
    with open(secret_path, "r", encoding="utf-8") as fh:
        raw = fh.read().rstrip("\r\n")
    if not raw:
        raise SystemExit(f"ERROR: secret file is empty: {secret_path}")
    normalized = unicodedata.normalize("NFKC", raw).encode("utf-8")
    salt = secrets.token_bytes(16)
    salted_password = hashlib.pbkdf2_hmac("sha256", normalized, salt, iterations, dklen=32)
    client_key = hmac.new(salted_password, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted_password, b"Server Key", hashlib.sha256).digest()
    return (
        f"SCRAM-SHA-256${iterations}:{base64.b64encode(salt).decode('ascii')}"
        f"${base64.b64encode(stored_key).decode('ascii')}:{base64.b64encode(server_key).decode('ascii')}"
    )


app_path, mig_path, audit_path = sys.argv[1:4]
rows = [
    ("app", build_scram_sha256_verifier(app_path)),
    ("migrator", build_scram_sha256_verifier(mig_path)),
]
if audit_path:
    rows.append(("audit", build_scram_sha256_verifier(audit_path)))

sys.stdout.write(
    """BEGIN;
SET LOCAL log_statement = 'none';
SET LOCAL log_min_duration_statement = -1;

\\o /dev/null
SELECT pg_catalog.set_config('bytemoot._db_name', :'db_name', true);
SELECT pg_catalog.set_config('bytemoot._schema_owner', :'schema_owner', true);
SELECT pg_catalog.set_config('bytemoot._migrator_role', :'migrator_role', true);
SELECT pg_catalog.set_config('bytemoot._app_role', :'app_role', true);
SELECT pg_catalog.set_config('bytemoot._audit_maint', :'audit_maint', true);
SELECT pg_catalog.set_config('bytemoot._audit_op', :'audit_op', true);
\\o

CREATE TEMP TABLE pg_temp._bytemoot_role_creds (
    slot text PRIMARY KEY,
    verifier text NOT NULL
) ON COMMIT DROP;

COPY pg_temp._bytemoot_role_creds (slot, verifier) FROM STDIN WITH (FORMAT text);
"""
)
for slot, verifier in rows:
    sys.stdout.write(f"{slot}\t{verifier}\n")

sys.stdout.write(
    """\\.

"""
)
PY
cat <<'SQL'
DO $$
DECLARE
    v_db          text := pg_catalog.current_setting('bytemoot._db_name');
    v_owner       text := pg_catalog.current_setting('bytemoot._schema_owner');
    v_migrator    text := pg_catalog.current_setting('bytemoot._migrator_role');
    v_app         text := pg_catalog.current_setting('bytemoot._app_role');
    v_audit_maint text := pg_catalog.current_setting('bytemoot._audit_maint');
    v_audit_op    text := pg_catalog.current_setting('bytemoot._audit_op');
    v_app_verifier   text;
    v_mig_verifier   text;
    v_audit_verifier text;
    rec              record;
BEGIN
    SELECT verifier INTO v_app_verifier FROM pg_temp._bytemoot_role_creds WHERE slot = 'app';
    SELECT verifier INTO v_mig_verifier FROM pg_temp._bytemoot_role_creds WHERE slot = 'migrator';
    SELECT verifier INTO v_audit_verifier FROM pg_temp._bytemoot_role_creds WHERE slot = 'audit';
    v_audit_verifier := COALESCE(v_audit_verifier, '');
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_owner) THEN
        EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', v_owner);
    ELSE
        EXECUTE format('ALTER ROLE %I WITH NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', v_owner);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_audit_maint) THEN
        EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', v_audit_maint);
    ELSE
        EXECUTE format('ALTER ROLE %I WITH NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', v_audit_maint);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_migrator) THEN
        EXECUTE format(
            'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS PASSWORD %L',
            v_migrator, v_mig_verifier
        );
    ELSE
        EXECUTE format(
            'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS PASSWORD %L',
            v_migrator, v_mig_verifier
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_app) THEN
        EXECUTE format(
            'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD %L',
            v_app, v_app_verifier
        );
    ELSE
        EXECUTE format(
            'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD %L',
            v_app, v_app_verifier
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_audit_op) THEN
        IF v_audit_verifier <> '' THEN
            EXECUTE format(
                'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS PASSWORD %L',
                v_audit_op, v_audit_verifier
            );
        ELSE
            EXECUTE format(
                'CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS',
                v_audit_op
            );
        END IF;
    ELSE
        IF v_audit_verifier <> '' THEN
            EXECUTE format(
                'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS PASSWORD %L',
                v_audit_op, v_audit_verifier
            );
        ELSE
            EXECUTE format(
                'ALTER ROLE %I WITH NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS',
                v_audit_op
            );
        END IF;
    END IF;

    -- Separation-of-duties role memberships.
    EXECUTE format('GRANT %I TO %I', v_owner, v_migrator);
    EXECUTE format('ALTER ROLE %I SET role = %L', v_migrator, v_owner);
    EXECUTE format('GRANT %I TO %I', v_audit_maint, v_audit_op);

    -- Explicitly strip unwanted memberships from app and migrator roles (idempotent without noisy warnings).
    FOR rec IN
        SELECT r.rolname AS grp, m.rolname AS mem
        FROM pg_catalog.pg_auth_members am
        JOIN pg_catalog.pg_roles r ON r.oid = am.roleid
        JOIN pg_catalog.pg_roles m ON m.oid = am.member
        WHERE (m.rolname = v_app AND r.rolname IN (v_owner, v_audit_maint, v_audit_op, v_migrator))
           OR (m.rolname = v_migrator AND r.rolname IN (v_audit_maint, v_audit_op))
    LOOP
        EXECUTE format('REVOKE %I FROM %I', rec.grp, rec.mem);
    END LOOP;

    -- Database & schema public lock-down.
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', v_db);
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I, %I, %I', v_db, v_app, v_migrator, v_audit_op);

    EXECUTE format('ALTER SCHEMA public OWNER TO %I', v_owner);
    EXECUTE 'REVOKE CREATE ON SCHEMA public FROM PUBLIC';
    EXECUTE format('REVOKE CREATE ON SCHEMA public FROM %I, %I', v_app, v_audit_op);
    EXECUTE format('GRANT USAGE ON SCHEMA public TO %I, %I', v_app, v_audit_op);
    EXECUTE format('GRANT USAGE, CREATE ON SCHEMA public TO %I', v_owner);

    -- Transfer ownership of all tables, partitioned tables, views, matviews, and unlinked sequences in public.
    FOR rec IN
        SELECT c.relname, c.relkind
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
          AND NOT EXISTS (
              SELECT 1 FROM pg_catalog.pg_depend d
              WHERE d.classid = 'pg_catalog.pg_class'::regclass
                AND d.objid = c.oid
                AND (d.deptype = 'e' OR (c.relkind = 'S' AND d.deptype IN ('a', 'i')))
          )
    LOOP
        IF rec.relkind IN ('r', 'p') THEN
            EXECUTE format('ALTER TABLE public.%I OWNER TO %I', rec.relname, v_owner);
        ELSIF rec.relkind = 'S' THEN
            BEGIN
                EXECUTE format('ALTER SEQUENCE public.%I OWNER TO %I', rec.relname, v_owner);
            EXCEPTION WHEN wrong_object_type OR feature_not_supported THEN
                NULL;
            END;
        ELSIF rec.relkind = 'v' THEN
            EXECUTE format('ALTER VIEW public.%I OWNER TO %I', rec.relname, v_owner);
        ELSIF rec.relkind = 'm' THEN
            EXECUTE format('ALTER MATERIALIZED VIEW public.%I OWNER TO %I', rec.relname, v_owner);
        END IF;
    END LOOP;

    -- Transfer ownership of all non-extension functions/procedures in public to schema owner.
    FOR rec IN
        SELECT p.proname, pg_catalog.pg_get_function_identity_arguments(p.oid) AS args, p.prokind
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
          AND NOT EXISTS (
              SELECT 1 FROM pg_catalog.pg_depend d
              WHERE d.classid = 'pg_catalog.pg_proc'::regclass
                AND d.objid = p.oid
                AND d.deptype = 'e'
          )
    LOOP
        IF rec.prokind = 'p' THEN
            EXECUTE format('ALTER PROCEDURE public.%I(%s) OWNER TO %I', rec.proname, rec.args, v_owner);
        ELSE
            EXECUTE format('ALTER FUNCTION public.%I(%s) OWNER TO %I', rec.proname, rec.args, v_owner);
        END IF;
    END LOOP;

    -- Default privileges for tables created by schema_owner / migrator in future migrations.
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
        v_owner, v_app
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO %I',
        v_owner, v_app
    );

    -- Runtime DML grants for app role across existing objects.
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I', v_app);
    EXECUTE format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO %I', v_app);

    -- Append-only lockdown on audit, escrow event, and economy ledger tables.
    IF to_regclass('public.siteconfig_change_log') IS NOT NULL THEN
        EXECUTE format('REVOKE ALL ON TABLE public.siteconfig_change_log FROM PUBLIC, %I', v_app);
        EXECUTE format('GRANT SELECT, INSERT ON TABLE public.siteconfig_change_log TO %I', v_app);
        EXECUTE format('GRANT UPDATE (actor_id) ON TABLE public.siteconfig_change_log TO %I', v_app);
        EXECUTE format('GRANT SELECT, UPDATE, DELETE ON TABLE public.siteconfig_change_log TO %I', v_audit_maint);
    END IF;

    IF to_regclass('public.escrow_event') IS NOT NULL THEN
        EXECUTE format('REVOKE ALL ON TABLE public.escrow_event FROM PUBLIC, %I', v_app);
        EXECUTE format('GRANT SELECT, INSERT ON TABLE public.escrow_event TO %I', v_app);
        EXECUTE format('GRANT SELECT, UPDATE, DELETE ON TABLE public.escrow_event TO %I', v_audit_maint);
    END IF;

    IF to_regclass('public.economy_ledger') IS NOT NULL THEN
        EXECUTE format('REVOKE ALL ON TABLE public.economy_ledger FROM PUBLIC, %I', v_app);
        EXECUTE format('GRANT SELECT, INSERT ON TABLE public.economy_ledger TO %I', v_app);
        EXECUTE format('GRANT SELECT, UPDATE, DELETE ON TABLE public.economy_ledger TO %I', v_audit_maint);
    END IF;
END
$$;

TRUNCATE TABLE pg_temp._bytemoot_role_creds;
COMMIT;
SQL
} | docker exec -i "$CONTAINER_ID" psql \
    -X \
    -U "$PG_SUPERUSER" \
    -d "$DB_NAME" \
    -v ON_ERROR_STOP=1 \
    -v db_name="$DB_NAME" \
    -v schema_owner="$SCHEMA_OWNER_ROLE" \
    -v migrator_role="$MIGRATOR_ROLE" \
    -v app_role="$APP_ROLE" \
    -v audit_maint="$AUDIT_MAINT_ROLE" \
    -v audit_op="$AUDIT_OP_ROLE" \
    -q

echo "POSTGRES ROLE HARDENING COMPLETE (4-role separation applied; zero credentials printed)."
