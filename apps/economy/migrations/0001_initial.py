import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Wallet",
            fields=[
                (
                    "user",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.RESTRICT,
                        primary_key=True,
                        related_name="economy_wallet",
                        serialize=False,
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                ("drumsticks", models.IntegerField(db_default=0, default=0)),
                ("experience", models.IntegerField(db_default=0, default=0)),
                ("level", models.SmallIntegerField(db_default=0, default=0)),
                ("checkin_streak", models.IntegerField(db_default=0, default=0)),
                ("total_checkins", models.IntegerField(db_default=0, default=0)),
                ("last_checkin_date", models.DateField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "economy_wallet",
            },
        ),
        migrations.CreateModel(
            name="LedgerEntry",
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
                            ("CHECKIN", "每日签到"),
                            ("CHECKIN_STREAK_BONUS", "连签加成"),
                            ("TOPIC_REWARD", "发帖奖励"),
                            ("REPLY_REWARD", "评论奖励"),
                            ("FREE_FEED_RECEIVED", "收到投喂"),
                            ("INVITE_REDEEM", "兑换邀请码"),
                            ("ADMIN_ADJUST", "系统调整"),
                        ],
                        max_length=24,
                    ),
                ),
                ("delta_drumsticks", models.IntegerField()),
                ("delta_experience", models.IntegerField()),
                ("balance_after", models.IntegerField()),
                ("ref_type", models.CharField(db_default="", default="", max_length=24)),
                ("ref_id", models.BigIntegerField(blank=True, null=True)),
                ("note", models.CharField(db_default="", default="", max_length=160)),
                ("idempotency_key", models.CharField(max_length=120, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="economy_ledger",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "economy_ledger",
            },
        ),
        migrations.CreateModel(
            name="FreeFeed",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "target_kind",
                    models.CharField(
                        choices=[("TOPIC", "主题"), ("REPLY", "回复")], max_length=16
                    ),
                ),
                ("target_id", models.BigIntegerField()),
                ("feed_date", models.DateField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "giver",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="feeds_given",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "recipient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="feeds_received",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "economy_free_feed",
            },
        ),
        migrations.AddIndex(
            model_name="wallet",
            index=models.Index(
                fields=["-total_checkins", "-checkin_streak", "-drumsticks", "user"],
                name="idx_wallet_checkin_rank",
            ),
        ),
        migrations.AddConstraint(
            model_name="wallet",
            constraint=models.CheckConstraint(
                condition=models.Q(("drumsticks__gte", 0)), name="wallet_drumsticks_nonneg"
            ),
        ),
        migrations.AddConstraint(
            model_name="wallet",
            constraint=models.CheckConstraint(
                condition=models.Q(("experience__gte", 0)), name="wallet_exp_nonneg"
            ),
        ),
        migrations.AddConstraint(
            model_name="wallet",
            constraint=models.CheckConstraint(
                condition=models.Q(("level__gte", 0), ("level__lte", 6)),
                name="wallet_level_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="wallet",
            constraint=models.CheckConstraint(
                condition=models.Q(("checkin_streak__gte", 0)), name="wallet_streak_nonneg"
            ),
        ),
        migrations.AddConstraint(
            model_name="wallet",
            constraint=models.CheckConstraint(
                condition=models.Q(("total_checkins__gte", 0)),
                name="wallet_total_checkins_nonneg",
            ),
        ),
        migrations.AddIndex(
            model_name="ledgerentry",
            index=models.Index(
                fields=["user", "-created_at"], name="idx_ledger_user_created"
            ),
        ),
        migrations.AddIndex(
            model_name="ledgerentry",
            index=models.Index(
                fields=["user", "kind", "-created_at"], name="idx_ledger_user_kind_created"
            ),
        ),
        migrations.AddConstraint(
            model_name="ledgerentry",
            constraint=models.CheckConstraint(
                condition=models.Q(("balance_after__gte", 0)), name="ledger_balance_nonneg"
            ),
        ),
        migrations.AddConstraint(
            model_name="ledgerentry",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "kind__in",
                        [
                            "CHECKIN",
                            "CHECKIN_STREAK_BONUS",
                            "TOPIC_REWARD",
                            "REPLY_REWARD",
                            "FREE_FEED_RECEIVED",
                            "INVITE_REDEEM",
                            "ADMIN_ADJUST",
                        ],
                    )
                ),
                name="ledger_kind_valid",
            ),
        ),
        migrations.AddIndex(
            model_name="freefeed",
            index=models.Index(fields=["giver", "feed_date"], name="idx_feed_giver_date"),
        ),
        migrations.AddIndex(
            model_name="freefeed",
            index=models.Index(fields=["target_kind", "target_id"], name="idx_feed_target"),
        ),
        migrations.AddConstraint(
            model_name="freefeed",
            constraint=models.UniqueConstraint(
                fields=("giver", "target_kind", "target_id"), name="uq_feed_giver_target"
            ),
        ),
        migrations.AddConstraint(
            model_name="freefeed",
            constraint=models.CheckConstraint(
                condition=models.Q(("giver", models.F("recipient")), _negated=True),
                name="feed_no_self_reward",
            ),
        ),
        migrations.AddConstraint(
            model_name="freefeed",
            constraint=models.CheckConstraint(
                condition=models.Q(("target_kind__in", ["TOPIC", "REPLY"])),
                name="feed_target_valid",
            ),
        ),
    ]
