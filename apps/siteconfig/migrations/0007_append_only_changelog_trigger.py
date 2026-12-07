"""Enforce database-level append-only immutability on siteconfig_change_log."""

from django.db import migrations

FORWARD_SQL = """
CREATE OR REPLACE FUNCTION bytemoot_guard_changelog_append_only()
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

DROP TRIGGER IF EXISTS trg_siteconfig_changelog_append_only ON siteconfig_change_log;
CREATE TRIGGER trg_siteconfig_changelog_append_only
    BEFORE UPDATE OR DELETE ON siteconfig_change_log
    FOR EACH ROW
    EXECUTE FUNCTION bytemoot_guard_changelog_append_only();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS trg_siteconfig_changelog_append_only ON siteconfig_change_log;
DROP FUNCTION IF EXISTS bytemoot_guard_changelog_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("siteconfig", "0006_runtime_config_and_site_seo"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
