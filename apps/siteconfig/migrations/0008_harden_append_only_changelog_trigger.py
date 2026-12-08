"""Enforce role-bound append-only authorization on siteconfig_change_log."""

from django.db import migrations

FORWARD_SQL = """
CREATE OR REPLACE FUNCTION public.bytemoot_is_audit_maintenance_authorized()
RETURNS boolean
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    role_oid oid;
BEGIN
    IF pg_catalog.current_setting('bytemoot.allow_audit_maintenance', true) IS DISTINCT FROM 'on' THEN
        RETURN false;
    END IF;

    SELECT oid INTO role_oid
    FROM pg_catalog.pg_roles
    WHERE rolname = 'bytemoot_audit_maintenance';

    IF role_oid IS NULL THEN
        RETURN false;
    END IF;

    RETURN pg_catalog.pg_has_role(session_user, role_oid, 'member');
END;
$$;

CREATE OR REPLACE FUNCTION public.bytemoot_guard_changelog_append_only()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF public.bytemoot_is_audit_maintenance_authorized() THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE'
       AND OLD.id IS NOT DISTINCT FROM NEW.id
       AND OLD.subject IS NOT DISTINCT FROM NEW.subject
       AND OLD.old_values IS NOT DISTINCT FROM NEW.old_values
       AND OLD.new_values IS NOT DISTINCT FROM NEW.new_values
       AND OLD.reason IS NOT DISTINCT FROM NEW.reason
       AND OLD.request_id IS NOT DISTINCT FROM NEW.request_id
       AND OLD.created_at IS NOT DISTINCT FROM NEW.created_at
       AND NEW.actor_id IS NULL THEN
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'siteconfig_change_log is append-only (operation % forbidden)', TG_OP
        USING ERRCODE = '55000';
END;
$$;
"""

REVERSE_SQL = """
CREATE OR REPLACE FUNCTION public.bytemoot_guard_changelog_append_only()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF current_setting('bytemoot.allow_audit_maintenance', true) = 'on' THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE'
       AND OLD.id IS NOT DISTINCT FROM NEW.id
       AND OLD.subject IS NOT DISTINCT FROM NEW.subject
       AND OLD.old_values IS NOT DISTINCT FROM NEW.old_values
       AND OLD.new_values IS NOT DISTINCT FROM NEW.new_values
       AND OLD.reason IS NOT DISTINCT FROM NEW.reason
       AND OLD.request_id IS NOT DISTINCT FROM NEW.request_id
       AND OLD.created_at IS NOT DISTINCT FROM NEW.created_at
       AND NEW.actor_id IS NULL THEN
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'siteconfig_change_log is append-only (operation % forbidden)', TG_OP
        USING ERRCODE = '55000';
END;
$$;

DROP FUNCTION IF EXISTS public.bytemoot_is_audit_maintenance_authorized();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("siteconfig", "0007_append_only_changelog_trigger"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
