"""Enforce database-level append-only immutability on economy_ledger."""

from django.db import migrations

FORWARD_SQL = """
CREATE OR REPLACE FUNCTION bytemoot_guard_economy_ledger_append_only()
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

DROP TRIGGER IF EXISTS trg_economy_ledger_append_only ON economy_ledger;
CREATE TRIGGER trg_economy_ledger_append_only
    BEFORE UPDATE OR DELETE ON economy_ledger
    FOR EACH ROW
    EXECUTE FUNCTION bytemoot_guard_economy_ledger_append_only();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS trg_economy_ledger_append_only ON economy_ledger;
DROP FUNCTION IF EXISTS bytemoot_guard_economy_ledger_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("economy", "0002_escrow_fee_discount_kind"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
