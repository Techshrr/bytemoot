import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("siteconfig", "0004_community_directory_item"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SiteAnnouncement",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("title", models.CharField(max_length=120)),
                ("body_md", models.TextField()),
                (
                    "level",
                    models.CharField(
                        choices=[("INFO", "公告"), ("EVENT", "活动"), ("WARNING", "维护")],
                        db_default="INFO",
                        default="INFO",
                        max_length=16,
                    ),
                ),
                ("show_banner", models.BooleanField(db_default=True, default=True)),
                ("show_modal", models.BooleanField(db_default=True, default=True)),
                ("is_active", models.BooleanField(db_default=True, default=True)),
                ("version", models.PositiveIntegerField(db_default=1, default=1)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "siteconfig_announcement",
                "indexes": [
                    models.Index(
                        fields=["is_active", "-updated_at", "-id"],
                        name="idx_announcement_active",
                    )
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("level__in", ["INFO", "EVENT", "WARNING"])),
                        name="announcement_level_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("version__gte", 1)),
                        name="announcement_version_positive",
                    ),
                ],
            },
        ),
    ]
