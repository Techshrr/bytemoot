import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("discussions", "0009_topic_kind_promo_lottery"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Lottery",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("prize_title", models.CharField(max_length=120)),
                (
                    "prize_description",
                    models.CharField(blank=True, db_default="", default="", max_length=600),
                ),
                ("winner_count", models.SmallIntegerField(db_default=1, default=1)),
                (
                    "entry_mode",
                    models.CharField(
                        choices=[("COMMENT", "评论即参与"), ("KEYWORD", "含指定口令参与")],
                        db_default="COMMENT",
                        default="COMMENT",
                        max_length=16,
                    ),
                ),
                ("entry_keyword", models.CharField(blank=True, db_default="", default="", max_length=60)),
                ("min_level", models.SmallIntegerField(db_default=0, default=0)),
                ("exclude_host", models.BooleanField(db_default=True, default=True)),
                ("deduplicate_user", models.BooleanField(db_default=True, default=True)),
                ("draw_at", models.DateTimeField()),
                (
                    "status",
                    models.CharField(
                        choices=[("OPEN", "进行中"), ("DRAWN", "已开奖"), ("CANCELLED", "已取消")],
                        db_default="OPEN",
                        default="OPEN",
                        max_length=16,
                    ),
                ),
                ("draw_seed", models.CharField(blank=True, db_default="", default="", max_length=64)),
                ("drawn_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "drawn_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "host",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="hosted_lotteries",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "topic",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="lottery",
                        to="discussions.Topic",
                    ),
                ),
            ],
            options={
                "db_table": "lotteries_lottery",
            },
        ),
        migrations.CreateModel(
            name="LotteryWinner",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("floor_no", models.PositiveBigIntegerField()),
                ("rank", models.SmallIntegerField()),
                (
                    "claim_status",
                    models.CharField(
                        choices=[
                            ("PENDING", "待发奖"),
                            ("FULFILLED", "已发奖"),
                            ("FORFEITED", "已弃权/补抽"),
                        ],
                        db_default="PENDING",
                        default="PENDING",
                        max_length=16,
                    ),
                ),
                (
                    "fulfillment_note",
                    models.CharField(blank=True, db_default="", default="", max_length=300),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "lottery",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="winners",
                        to="lotteries.lottery",
                    ),
                ),
                (
                    "reply",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="+",
                        to="discussions.reply",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.RESTRICT,
                        related_name="lottery_wins",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "lotteries_winner",
            },
        ),
        migrations.AddIndex(
            model_name="lottery",
            index=models.Index(fields=["status", "draw_at"], name="idx_lottery_status_draw_at"),
        ),
        migrations.AddIndex(
            model_name="lottery",
            index=models.Index(fields=["host", "-created_at"], name="idx_lottery_host_created"),
        ),
        migrations.AddConstraint(
            model_name="lottery",
            constraint=models.CheckConstraint(
                condition=models.Q(("winner_count__gte", 1), ("winner_count__lte", 50)),
                name="lottery_winner_count_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="lottery",
            constraint=models.CheckConstraint(
                condition=models.Q(("min_level__gte", 0), ("min_level__lte", 6)),
                name="lottery_min_level_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="lottery",
            constraint=models.CheckConstraint(
                condition=models.Q(("entry_mode__in", ["COMMENT", "KEYWORD"])),
                name="lottery_entry_mode_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="lottery",
            constraint=models.CheckConstraint(
                condition=models.Q(("status__in", ["OPEN", "DRAWN", "CANCELLED"])),
                name="lottery_status_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="lottery",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("entry_mode", "COMMENT"),
                    models.Q(("entry_mode", "KEYWORD"), models.Q(("entry_keyword", ""), _negated=True)),
                    _connector="OR",
                ),
                name="lottery_keyword_required",
            ),
        ),
        migrations.AddIndex(
            model_name="lotterywinner",
            index=models.Index(fields=["lottery", "rank"], name="idx_lottery_winner_lottery"),
        ),
        migrations.AddIndex(
            model_name="lotterywinner",
            index=models.Index(fields=["user", "-updated_at"], name="idx_lottery_winner_user"),
        ),
        migrations.AddConstraint(
            model_name="lotterywinner",
            constraint=models.UniqueConstraint(
                fields=("lottery", "user"), name="uq_lottery_winner_user"
            ),
        ),
        migrations.AddConstraint(
            model_name="lotterywinner",
            constraint=models.CheckConstraint(
                condition=models.Q(("rank__gte", 1)), name="lottery_winner_rank_positive"
            ),
        ),
        migrations.AddConstraint(
            model_name="lotterywinner",
            constraint=models.CheckConstraint(
                condition=models.Q(("claim_status__in", ["PENDING", "FULFILLED", "FORFEITED"])),
                name="lottery_winner_claim_valid",
            ),
        ),
    ]
