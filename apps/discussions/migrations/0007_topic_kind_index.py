from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [("discussions", "0006_topic_kind_and_resolution")]

    operations = [
        AddIndexConcurrently(
            model_name="topic",
            index=models.Index(
                fields=["kind", "-is_pinned", "-last_activity_at", "-id"],
                condition=models.Q(status="PUBLISHED"),
                name="idx_topics_kind_feed",
            ),
        ),
    ]
