"""Enforce database-level append-only immutability on escrow_event."""

from django.db import migrations

FORWARD_SQL = """
CREATE OR REPLACE FUNCTION bytemoot_guard_escrow_event_append_only()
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

    RAISE EXCEPTION 'escrow_event is append-only (operation % forbidden)', TG_OP
        USING ERRCODE = '55000';
END;
$$;

DROP TRIGGER IF EXISTS trg_escrow_event_append_only ON escrow_event;
CREATE TRIGGER trg_escrow_event_append_only
    BEFORE UPDATE OR DELETE ON escrow_event
    FOR EACH ROW
    EXECUTE FUNCTION bytemoot_guard_escrow_event_append_only();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS trg_escrow_event_append_only ON escrow_event;
DROP FUNCTION IF EXISTS bytemoot_guard_escrow_event_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("escrow", "0002_escrow_policy_version"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
