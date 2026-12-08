from django.conf import settings
from django.db import models


class Lottery(models.Model):
    class EntryMode(models.TextChoices):
        COMMENT = "COMMENT", "评论即参与"
        KEYWORD = "KEYWORD", "含指定口令参与"

    class Status(models.TextChoices):
        OPEN = "OPEN", "进行中"
        DRAWN = "DRAWN", "已开奖"
        CANCELLED = "CANCELLED", "已取消"

    topic = models.OneToOneField(
        "discussions.Topic",
        on_delete=models.RESTRICT,
        related_name="lottery",
    )
    host = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="hosted_lotteries",
    )
    prize_title = models.CharField(max_length=120)
    prize_description = models.CharField(max_length=600, blank=True, default="", db_default="")
    winner_count = models.SmallIntegerField(default=1, db_default=1)
    entry_mode = models.CharField(
        max_length=16,
        choices=EntryMode,
        default=EntryMode.COMMENT,
        db_default=EntryMode.COMMENT,
    )
    entry_keyword = models.CharField(max_length=60, blank=True, default="", db_default="")
    min_level = models.SmallIntegerField(default=0, db_default=0)
    exclude_host = models.BooleanField(default=True, db_default=True)
    deduplicate_user = models.BooleanField(default=True, db_default=True)
    draw_at = models.DateTimeField()
    status = models.CharField(
        max_length=16,
        choices=Status,
        default=Status.OPEN,
        db_default=Status.OPEN,
    )
    draw_seed = models.CharField(max_length=64, blank=True, default="", db_default="")
    drawn_at = models.DateTimeField(null=True, blank=True)
    drawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "lotteries_lottery"
        indexes = [
            models.Index(fields=["status", "draw_at"], name="idx_lottery_status_draw_at"),
            models.Index(fields=["host", "-created_at"], name="idx_lottery_host_created"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(winner_count__gte=1, winner_count__lte=50),
                name="lottery_winner_count_range",
            ),
            models.CheckConstraint(
                condition=models.Q(min_level__gte=0, min_level__lte=6),
                name="lottery_min_level_range",
            ),
            models.CheckConstraint(
                condition=models.Q(entry_mode__in=["COMMENT", "KEYWORD"]),
                name="lottery_entry_mode_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["OPEN", "DRAWN", "CANCELLED"]),
                name="lottery_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(entry_mode="COMMENT")
                    | (models.Q(entry_mode="KEYWORD") & ~models.Q(entry_keyword=""))
                ),
                name="lottery_keyword_required",
            ),
        ]


class LotteryWinner(models.Model):
    class ClaimStatus(models.TextChoices):
        PENDING = "PENDING", "待发奖"
        FULFILLED = "FULFILLED", "已发奖"
        FORFEITED = "FORFEITED", "已弃权/补抽"

    lottery = models.ForeignKey(Lottery, on_delete=models.RESTRICT, related_name="winners")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="lottery_wins",
    )
    reply = models.ForeignKey("discussions.Reply", on_delete=models.RESTRICT, related_name="+")
    floor_no = models.PositiveBigIntegerField()
    rank = models.SmallIntegerField()
    claim_status = models.CharField(
        max_length=16,
        choices=ClaimStatus,
        default=ClaimStatus.PENDING,
        db_default=ClaimStatus.PENDING,
    )
    fulfillment_note = models.CharField(max_length=300, blank=True, default="", db_default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "lotteries_winner"
        indexes = [
            models.Index(fields=["lottery", "rank"], name="idx_lottery_winner_lottery"),
            models.Index(fields=["user", "-updated_at"], name="idx_lottery_winner_user"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["lottery", "user"], name="uq_lottery_winner_user"),
            models.CheckConstraint(
                condition=models.Q(rank__gte=1),
                name="lottery_winner_rank_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(claim_status__in=["PENDING", "FULFILLED", "FORFEITED"]),
                name="lottery_winner_claim_valid",
            ),
        ]
