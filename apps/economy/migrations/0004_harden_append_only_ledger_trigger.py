"""Enforce role-bound append-only authorization on economy_ledger."""

from django.db import migrations

FORWARD_SQL = """
CREATE OR REPLACE FUNCTION public.bytemoot_guard_economy_ledger_append_only()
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

    RAISE EXCEPTION 'economy_ledger is append-only (operation % forbidden)', TG_OP
        USING ERRCODE = '55000';
END;
$$;
"""

REVERSE_SQL = """
CREATE OR REPLACE FUNCTION public.bytemoot_guard_economy_ledger_append_only()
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

    RAISE EXCEPTION 'economy_ledger is append-only (operation % forbidden)', TG_OP
        USING ERRCODE = '55000';
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("economy", "0003_append_only_ledger_trigger"),
        ("siteconfig", "0008_harden_append_only_changelog_trigger"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
