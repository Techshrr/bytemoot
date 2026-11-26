from django.db import migrations


def seed_closed_policy(apps, schema_editor):
    policy = apps.get_model('siteconfig', 'RegistrationPolicy')
    policy.objects.using(schema_editor.connection.alias).get_or_create(
        pk=1,
        defaults={
            'mode': 'CLOSED',
            'email_signup_enabled': True,
            'google_signup_enabled': False,
            'github_signup_enabled': False,
            'version': 1,
        },
    )


class Migration(migrations.Migration):
    dependencies = [('siteconfig', '0001_initial')]

    # Preserve an operator's current policy on reversal. Removing this seed migration
    # must not erase authorization state; reversing 0001 drops the table separately.
    operations = [migrations.RunPython(seed_closed_policy, migrations.RunPython.noop)]
