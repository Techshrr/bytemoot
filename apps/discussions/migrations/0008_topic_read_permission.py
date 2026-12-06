from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("discussions", "0007_topic_kind_index"),
    ]

    operations = [
        migrations.AddField(
            model_name="topic",
            name="read_permission",
            field=models.CharField(
                choices=[
                    ("PUBLIC", "公开可见"),
                    ("LOGIN", "登录可见"),
                    ("REPLY", "回复后可见"),
                    ("LEVEL", "指定等级可见"),
                ],
                db_default="PUBLIC",
                default="PUBLIC",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="topic",
            name="min_read_level",
            field=models.SmallIntegerField(db_default=0, default=0),
        ),
        migrations.AddConstraint(
            model_name="topic",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("read_permission__in", ["PUBLIC", "LOGIN", "REPLY", "LEVEL"])
                ),
                name="topic_read_permission_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="topic",
            constraint=models.CheckConstraint(
                condition=models.Q(("min_read_level__gte", 0), ("min_read_level__lte", 6)),
                name="topic_min_read_level_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="topic",
            constraint=models.CheckConstraint(
                condition=(
                    (models.Q(("read_permission", "LEVEL")) & models.Q(("min_read_level__gte", 1)))
                    | (
                        models.Q(("read_permission", "LEVEL"), _negated=True)
                        & models.Q(("min_read_level", 0))
                    )
                ),
                name="topic_min_read_level_consistent",
            ),
        ),
    ]
