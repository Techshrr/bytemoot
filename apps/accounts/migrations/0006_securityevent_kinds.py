from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0005_user_session_revision"),
    ]

    operations = [
        migrations.AlterField(
            model_name="securityevent",
            name="kind",
            field=models.CharField(
                choices=[
                    ("LOGIN_SUCCEEDED", "Login Succeeded"),
                    ("EMAIL_VERIFIED", "Email Verified"),
                    ("PASSWORD_RESET", "Password Reset"),
                    ("SOCIAL_LINKED", "Social Linked"),
                    ("SOCIAL_UNLINKED", "Social Unlinked"),
                    ("SESSIONS_REVOKED", "Sessions Revoked"),
                ],
                max_length=48,
            ),
        ),
    ]
