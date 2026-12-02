from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("moderation", "0003_rolegrant"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="report",
            index=models.Index(fields=["reporter", "-created_at"], name="idx_report_reporter"),
        ),
        migrations.AddIndex(
            model_name="action",
            index=models.Index(fields=["actor", "-created_at"], name="idx_moderation_actor"),
        ),
    ]
