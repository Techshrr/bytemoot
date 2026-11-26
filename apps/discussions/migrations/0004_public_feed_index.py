from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [("discussions", "0003_replyrevision_topicrevision")]

    operations = [
        AddIndexConcurrently(
            model_name="topic",
            index=models.Index(
                fields=["-is_pinned", "-last_activity_at", "-id"],
                condition=models.Q(status="PUBLISHED"),
                name="idx_topics_public_feed",
            ),
        ),
    ]
