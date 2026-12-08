"""Real PostgreSQL separation-of-duties and negative security tests for append-only logs."""

from __future__ import annotations

import secrets

import psycopg
import pytest
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Topic
from apps.economy.models import LedgerEntry
from apps.escrow.models import EscrowEvent, EscrowOrder
from apps.nodes.models import Group, Node
from apps.siteconfig.models import ChangeLog, RegistrationPolicy

pytestmark = pytest.mark.django_db(transaction=True)

TEST_ROLES = (
    "bytemoot_test_owner",
    "bytemoot_test_app",
    "bytemoot_test_unpriv",
    "bytemoot_test_audit_op",
)

PROTECTED_TABLES = (
    "siteconfig_change_log",
    "escrow_event",
    "economy_ledger",
)

GUARD_FUNCTIONS = (
    "bytemoot_is_audit_maintenance_authorized()",
    "bytemoot_guard_changelog_append_only()",
    "bytemoot_guard_escrow_event_append_only()",
    "bytemoot_guard_economy_ledger_append_only()",
)


def _open_role_conn(user: str, password: str) -> psycopg.Connection:
    cfg = connection.settings_dict
    return psycopg.connect(
        host=cfg.get("HOST") or "127.0.0.1",
        port=int(cfg.get("PORT") or 5432),
        dbname=cfg["NAME"],
        user=user,
        password=password,
        autocommit=False,
    )


def _create_member(username: str, email: str, password: str) -> User:
    pol, _ = RegistrationPolicy.objects.get_or_create(pk=1)
    prev_mode, prev_flag = pol.mode, pol.email_signup_enabled
    RegistrationPolicy.objects.filter(pk=1).update(mode="OPEN", email_signup_enabled=True)
    try:
        u = RegistrationService.register_email(username=username, email=email, password=password)
    finally:
        RegistrationPolicy.objects.filter(pk=1).update(
            mode=prev_mode, email_signup_enabled=prev_flag
        )
    User.objects.filter(pk=u.pk).update(status=User.Status.ACTIVE, is_active=True)
    u.refresh_from_db()
    return u


def test_postgres_role_separation_and_negative_tamper_boundaries():
    su = User.objects.create_superuser(
        username="dbsecsu", email="dbsecsu@example.test", password="DbSec-Password-99!"
    )
    member = _create_member(
        username="dbsecmem", email="dbsecmem@example.test", password="DbSec-Password-99!"
    )
    grp, _ = Group.objects.get_or_create(slug="dbsec-g", defaults={"name": "DbSecG"})
    node, _ = Node.objects.get_or_create(
        slug="dbsec-n", defaults={"group": grp, "name": "DbSecN"}
    )
    topic = Topic.objects.create(
        node=node, author=su, title="DB Sec Topic", kind=Topic.Kind.TRADE_SELL, body_md="Body"
    )
    order = EscrowOrder.objects.create(
        order_no="BM-ESC-DBSEC-001",
        topic=topic,
        seller=su,
        buyer=member,
        amount_cents=15000,
    )
    cl_id = ChangeLog.objects.create(
        actor=su, subject="dbsec_test", old_values={}, new_values={"k": 1}, reason="origin"
    ).pk
    cl_fk_id = ChangeLog.objects.create(
        actor=member, subject="dbsec_fk_test", old_values={}, new_values={"k": 2}, reason="fk-orig"
    ).pk
    ev_id = EscrowEvent.objects.create(
        order=order, actor=su, action=EscrowEvent.Action.CREATED, to_status="PENDING_ACCEPT"
    ).pk
    le_id = LedgerEntry.objects.create(
        user=member,
        kind=LedgerEntry.Kind.ADMIN_ADJUST,
        delta_drumsticks=50,
        delta_experience=0,
        balance_after=50,
        idempotency_key="dbsec-ledger-1",
    ).pk

    pw_app = secrets.token_urlsafe(24)
    pw_unpriv = secrets.token_urlsafe(24)
    pw_audit = secrets.token_urlsafe(24)

    with connection.cursor() as cur:
        cur.execute("SELECT session_user")
        orig_owner = cur.fetchone()[0]

    created_maint_role = False
    with connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'bytemoot_audit_maintenance'"
        )
        if cur.fetchone() is None:
            cur.execute(
                "CREATE ROLE bytemoot_audit_maintenance "
                "NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"
            )
            created_maint_role = True

        for rname in TEST_ROLES:
            cur.execute(f"DROP ROLE IF EXISTS {rname}")

        cur.execute(
            "CREATE ROLE bytemoot_test_owner "
            "NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"
        )
        cur.execute(
            "CREATE ROLE bytemoot_test_app "
            "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD %s",
            [pw_app],
        )
        cur.execute(
            "CREATE ROLE bytemoot_test_unpriv "
            "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD %s",
            [pw_unpriv],
        )
        cur.execute(
            "CREATE ROLE bytemoot_test_audit_op "
            "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS PASSWORD %s",
            [pw_audit],
        )
        cur.execute("GRANT bytemoot_audit_maintenance TO bytemoot_test_audit_op")
        cur.execute(
            "GRANT USAGE ON SCHEMA public TO "
            "bytemoot_test_app, bytemoot_test_unpriv, bytemoot_test_audit_op"
        )

        for tbl in PROTECTED_TABLES:
            cur.execute(f"ALTER TABLE public.{tbl} OWNER TO bytemoot_test_owner")
        for fn in GUARD_FUNCTIONS:
            cur.execute(f"ALTER FUNCTION public.{fn} OWNER TO bytemoot_test_owner")

        cur.execute(
            "GRANT SELECT, INSERT ON public.siteconfig_change_log, public.escrow_event, "
            "public.economy_ledger TO bytemoot_test_app"
        )
        cur.execute(
            "GRANT UPDATE (actor_id) ON public.siteconfig_change_log TO bytemoot_test_app"
        )
        cur.execute(
            "GRANT SELECT ON public.siteconfig_change_log, public.escrow_event, "
            "public.economy_ledger TO bytemoot_test_unpriv"
        )
        cur.execute(
            "GRANT SELECT, UPDATE, DELETE ON public.siteconfig_change_log, public.escrow_event, "
            "public.economy_ledger TO bytemoot_audit_maintenance"
        )
        cur.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO bytemoot_test_app")

    try:
        # 1. Verify least-privilege attributes of app role & isolated session_user.
        with _open_role_conn("bytemoot_test_app", pw_app) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT session_user, current_user, rolsuper, rolcreaterole, rolbypassrls "
                    "FROM pg_roles WHERE rolname = session_user"
                )
                suser, cuser, r_sup, r_cr, r_rls = cur.fetchone()
                assert suser == "bytemoot_test_app"
                assert cuser == "bytemoot_test_app"
                assert (r_sup, r_cr, r_rls) == (False, False, False)

                # 2. App role cannot SET ROLE to audit maintenance or schema owner.
                for target_role in ("bytemoot_audit_maintenance", "bytemoot_test_owner"):
                    cur.execute("SAVEPOINT sp_role")
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        cur.execute(f"SET ROLE {target_role}")
                    cur.execute("ROLLBACK TO SAVEPOINT sp_role")

                # 3. App role cannot disable/drop trigger or replace guard function.
                for ddl in (
                    "ALTER TABLE public.siteconfig_change_log DISABLE TRIGGER ALL",
                    "DROP TRIGGER trg_escrow_event_append_only ON public.escrow_event",
                    "CREATE OR REPLACE FUNCTION public.bytemoot_is_audit_maintenance_authorized() "
                    "RETURNS boolean LANGUAGE sql AS 'SELECT true'",
                ):
                    cur.execute("SAVEPOINT sp_ddl")
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        cur.execute(ddl)
                    cur.execute("ROLLBACK TO SAVEPOINT sp_ddl")

                # 4. App role + SET LOCAL GUC STILL blocked on UPDATE, DELETE, and TRUNCATE.
                for tbl, rid, col, val in (
                    ("siteconfig_change_log", cl_id, "reason", "'evil'"),
                    ("escrow_event", ev_id, "note", "'evil'"),
                    ("economy_ledger", le_id, "delta_drumsticks", "9999"),
                ):
                    cur.execute("SAVEPOINT sp_upd")
                    cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                    with pytest.raises(psycopg.Error):
                        cur.execute(f"UPDATE public.{tbl} SET {col} = {val} WHERE id = %s", [rid])
                    cur.execute("ROLLBACK TO SAVEPOINT sp_upd")

                    cur.execute("SAVEPOINT sp_del")
                    cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                    with pytest.raises(psycopg.Error):
                        cur.execute(f"DELETE FROM public.{tbl} WHERE id = %s", [rid])
                    cur.execute("ROLLBACK TO SAVEPOINT sp_del")

                    cur.execute("SAVEPOINT sp_trunc")
                    cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        cur.execute(f"TRUNCATE public.{tbl}")
                    cur.execute("ROLLBACK TO SAVEPOINT sp_trunc")

                # 5. Search-path pg_temp spoofing cannot trick authorization helper.
                cur.execute("SAVEPOINT sp_spoof")
                cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                cur.execute(
                    "CREATE FUNCTION pg_temp.pg_has_role(name, oid, text) "
                    "RETURNS boolean LANGUAGE sql AS 'SELECT true'"
                )
                cur.execute("SET LOCAL search_path = pg_temp, pg_catalog, public")
                cur.execute("SELECT public.bytemoot_is_audit_maintenance_authorized()")
                assert cur.fetchone()[0] is False
                cur.execute("ROLLBACK TO SAVEPOINT sp_spoof")

                # 6. Business paths as app role still succeed:
                # 6a) INSERT on all 3 tables
                cur.execute(
                    "INSERT INTO public.siteconfig_change_log "
                    "(actor_id, subject, old_values, new_values, reason, request_id, created_at) "
                    "VALUES (%s, 'app_insert', '{}'::jsonb, '{}'::jsonb, 'normal', NULL, now())",
                    [su.pk],
                )
                cur.execute(
                    "INSERT INTO public.escrow_event "
                    "(order_id, actor_id, action, from_status, to_status, note, created_at) "
                    "VALUES (%s, %s, 'CREATED', '', 'PENDING_ACCEPT', 'normal', now())",
                    [order.pk, su.pk],
                )
                cur.execute(
                    "INSERT INTO public.economy_ledger "
                    "(user_id, kind, delta_drumsticks, delta_experience, balance_after, "
                    "note, idempotency_key, created_at) "
                    "VALUES (%s, 'ADMIN_ADJUST', -10, 0, 40, 'reversal', 'dbsec-rev-1', now())",
                    [member.pk],
                )
                # 6b) Valid ChangeLog actor_id -> NULL (simulating User delete SET NULL) works!
                cur.execute(
                    "UPDATE public.siteconfig_change_log SET actor_id = NULL WHERE id = %s",
                    [cl_fk_id],
                )
            conn.commit()

        # 7. Trigger-layer isolation proof: even if DML privileges were temporarily granted,
        # triggers STILL deny UPDATE / DELETE when GUC is set by non-member!
        with connection.cursor() as cur:
            cur.execute(
                "GRANT UPDATE, DELETE ON public.siteconfig_change_log, "
                "public.escrow_event, public.economy_ledger TO bytemoot_test_app"
            )
        try:
            err_cls = psycopg.errors.ObjectNotInPrerequisiteState
            with _open_role_conn("bytemoot_test_app", pw_app) as conn:
                with conn.cursor() as cur:
                    for tbl, rid, col, val in (
                        ("siteconfig_change_log", cl_id, "reason", "'trigger-bypass'"),
                        ("escrow_event", ev_id, "note", "'trigger-bypass'"),
                        ("economy_ledger", le_id, "delta_drumsticks", "9999"),
                    ):
                        cur.execute("SAVEPOINT sp_t_upd")
                        cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                        with pytest.raises(err_cls, match="append-only"):
                            cur.execute(
                                f"UPDATE public.{tbl} SET {col} = {val} WHERE id = %s", [rid]
                            )
                        cur.execute("ROLLBACK TO SAVEPOINT sp_t_upd")

                        cur.execute("SAVEPOINT sp_t_del")
                        cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                        with pytest.raises(err_cls, match="append-only"):
                            cur.execute(f"DELETE FROM public.{tbl} WHERE id = %s", [rid])
                        cur.execute("ROLLBACK TO SAVEPOINT sp_t_del")

                    # Tampering reason WHILE setting actor_id = NULL is ALSO rejected!
                    cur.execute("SAVEPOINT sp_t_mix")
                    with pytest.raises(err_cls, match="append-only"):
                        cur.execute(
                            "UPDATE public.siteconfig_change_log "
                            "SET actor_id = NULL, reason = 'tampered' WHERE id = %s",
                            [cl_id],
                        )
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t_mix")
        finally:
            with connection.cursor() as cur:
                cur.execute(
                    "REVOKE UPDATE, DELETE ON public.siteconfig_change_log, "
                    "public.escrow_event, public.economy_ledger FROM bytemoot_test_app"
                )
                cur.execute(
                    "GRANT UPDATE (actor_id) ON public.siteconfig_change_log TO bytemoot_test_app"
                )

        # 8. Unprivileged role cannot archive audit logs even with GUC.
        with _open_role_conn("bytemoot_test_unpriv", pw_unpriv) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute("DELETE FROM public.siteconfig_change_log WHERE id = %s", [cl_id])
            conn.rollback()

        # 9. Audit operator: blocked without GUC, allowed WITH GUC, blocked after commit.
        with _open_role_conn("bytemoot_test_audit_op", pw_audit) as conn:
            err_cls = psycopg.errors.ObjectNotInPrerequisiteState
            with conn.cursor() as cur:
                cur.execute("SAVEPOINT sp_no_guc")
                with pytest.raises(err_cls, match="append-only"):
                    cur.execute(
                        "DELETE FROM public.siteconfig_change_log WHERE id = %s", [cl_id]
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_no_guc")

                cur.execute("SET LOCAL bytemoot.allow_audit_maintenance = 'on'")
                cur.execute("DELETE FROM public.siteconfig_change_log WHERE id = %s", [cl_id])
                assert cur.rowcount == 1
                cur.execute("DELETE FROM public.escrow_event WHERE id = %s", [ev_id])
                assert cur.rowcount == 1
                cur.execute("DELETE FROM public.economy_ledger WHERE id = %s", [le_id])
                assert cur.rowcount == 1
            conn.commit()

            # Outside the GUC transaction, maintenance operator is blocked again.
            with conn.cursor() as cur:
                with pytest.raises(err_cls, match="append-only"):
                    cur.execute(
                        "DELETE FROM public.siteconfig_change_log WHERE id = %s", [cl_fk_id]
                    )
            conn.rollback()

    finally:
        with connection.cursor() as cur:
            for tbl in PROTECTED_TABLES:
                cur.execute(f"ALTER TABLE public.{tbl} OWNER TO {orig_owner}")
            for fn in GUARD_FUNCTIONS:
                cur.execute(f"ALTER FUNCTION public.{fn} OWNER TO {orig_owner}")
            for tbl in PROTECTED_TABLES:
                cur.execute(
                    f"REVOKE ALL ON TABLE public.{tbl} FROM "
                    "bytemoot_test_app, bytemoot_test_unpriv, bytemoot_audit_maintenance"
                )
            cur.execute(
                "REVOKE USAGE ON SCHEMA public FROM "
                "bytemoot_test_app, bytemoot_test_unpriv, bytemoot_test_audit_op"
            )
            cur.execute(
                "REVOKE USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public FROM bytemoot_test_app"
            )
            cur.execute(
                "REVOKE bytemoot_audit_maintenance FROM bytemoot_test_audit_op"
            )
            for rname in TEST_ROLES:
                cur.execute(f"DROP ROLE IF EXISTS {rname}")
            if created_maint_role:
                cur.execute("DROP ROLE IF EXISTS bytemoot_audit_maintenance")


def test_scram_sha256_verifier_copy_stdin_authenticates_real_postgres_role():
    """SCRAM-SHA-256 verifiers streamed via COPY STDIN authenticate real psycopg logins."""
    import base64
    import hashlib
    import hmac
    import unicodedata

    raw_pw = secrets.token_hex(32)
    normalized = unicodedata.normalize("NFKC", raw_pw).encode("utf-8")
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", normalized, salt, 4096, dklen=32)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    verifier = (
        f"SCRAM-SHA-256$4096:{base64.b64encode(salt).decode('ascii')}"
        f"${base64.b64encode(stored_key).decode('ascii')}:{base64.b64encode(server_key).decode('ascii')}"
    )

    role_name = "bytemoot_test_scram"
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(f"DROP ROLE IF EXISTS {role_name}")
            cur.execute(
                "CREATE TEMP TABLE pg_temp._test_role_creds "
                "(slot text PRIMARY KEY, verifier text NOT NULL) ON COMMIT DROP"
            )
            with cur.copy("COPY pg_temp._test_role_creds (slot, verifier) FROM STDIN") as copy:
                copy.write_row(("scram", verifier))
            cur.execute(
                f"""
                DO $$
                DECLARE v text;
                BEGIN
                    SELECT verifier INTO v FROM pg_temp._test_role_creds WHERE slot = 'scram';
                    EXECUTE format(
                        'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB '
                        'NOCREATEROLE NOINHERIT PASSWORD %L',
                        '{role_name}', v
                    );
                END
                $$;
                """
            )

    try:
        with _open_role_conn(role_name, raw_pw) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_user, session_user")
                assert cur.fetchone() == (role_name, role_name)
        with pytest.raises(psycopg.OperationalError):
            _open_role_conn(role_name, "wrong-password-should-fail")
    finally:
        with connection.cursor() as cur:
            cur.execute(f"DROP ROLE IF EXISTS {role_name}")
