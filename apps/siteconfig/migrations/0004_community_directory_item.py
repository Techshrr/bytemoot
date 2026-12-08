import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("siteconfig", "0003_sitesettings"),
    ]

    operations = [
        migrations.CreateModel(
            name="CommunityDirectoryItem",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("FRIEND_LINK", "友站链接"),
                            ("PARTNER", "合作商家"),
                            ("PROMO", "推广合作"),
                        ],
                        default="FRIEND_LINK",
                        max_length=16,
                    ),
                ),
                ("title", models.CharField(max_length=80)),
                (
                    "url",
                    models.URLField(
                        max_length=512,
                        validators=[
                            django.core.validators.URLValidator(schemes=["http", "https"])
                        ],
                    ),
                ),
                ("description", models.CharField(blank=True, db_default="", default="", max_length=240)),
                ("badge_text", models.CharField(blank=True, db_default="", default="", max_length=32)),
                ("sort_order", models.IntegerField(db_default=0, default=0)),
                ("is_active", models.BooleanField(db_default=True, default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "siteconfig_directory_item",
                "indexes": [
                    models.Index(
                        fields=["kind", "is_active", "sort_order", "id"],
                        name="idx_directory_kind_active",
                    )
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ["FRIEND_LINK", "PARTNER", "PROMO"])),
                        name="directory_kind_valid",
                    )
                ],
            },
        ),
    ]
