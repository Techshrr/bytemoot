from django.conf import settings
from django.db import models


class Wallet(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        primary_key=True,
        on_delete=models.RESTRICT,
        related_name="economy_wallet",
    )
    drumsticks = models.IntegerField(default=0, db_default=0)
    experience = models.IntegerField(default=0, db_default=0)
    level = models.SmallIntegerField(default=0, db_default=0)
    checkin_streak = models.IntegerField(default=0, db_default=0)
    total_checkins = models.IntegerField(default=0, db_default=0)
    last_checkin_date = models.DateField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "economy_wallet"
        indexes = [
            models.Index(
                fields=["-total_checkins", "-checkin_streak", "-drumsticks", "user"],
                name="idx_wallet_checkin_rank",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(drumsticks__gte=0), name="wallet_drumsticks_nonneg"
            ),
            models.CheckConstraint(
                condition=models.Q(experience__gte=0), name="wallet_exp_nonneg"
            ),
            models.CheckConstraint(
                condition=models.Q(level__gte=0, level__lte=6), name="wallet_level_range"
            ),
            models.CheckConstraint(
                condition=models.Q(checkin_streak__gte=0), name="wallet_streak_nonneg"
            ),
            models.CheckConstraint(
                condition=models.Q(total_checkins__gte=0), name="wallet_total_checkins_nonneg"
            ),
        ]


class LedgerEntry(models.Model):
    class Kind(models.TextChoices):
        CHECKIN = "CHECKIN", "每日签到"
        CHECKIN_STREAK_BONUS = "CHECKIN_STREAK_BONUS", "连签加成"
        TOPIC_REWARD = "TOPIC_REWARD", "发帖奖励"
        REPLY_REWARD = "REPLY_REWARD", "评论奖励"
        FREE_FEED_RECEIVED = "FREE_FEED_RECEIVED", "收到投喂"
        INVITE_REDEEM = "INVITE_REDEEM", "兑换邀请码"
        ESCROW_FEE_DISCOUNT = "ESCROW_FEE_DISCOUNT", "担保手续费抵扣"
        ADMIN_ADJUST = "ADMIN_ADJUST", "系统调整"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.RESTRICT, related_name="economy_ledger"
    )
    kind = models.CharField(max_length=24, choices=Kind)
    delta_drumsticks = models.IntegerField()
    delta_experience = models.IntegerField()
    balance_after = models.IntegerField()
    ref_type = models.CharField(max_length=24, default="", db_default="")
    ref_id = models.BigIntegerField(null=True, blank=True)
    note = models.CharField(max_length=160, default="", db_default="")
    idempotency_key = models.CharField(max_length=120, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "economy_ledger"
        indexes = [
            models.Index(fields=["user", "-created_at"], name="idx_ledger_user_created"),
            models.Index(
                fields=["user", "kind", "-created_at"], name="idx_ledger_user_kind_created"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(balance_after__gte=0), name="ledger_balance_nonneg"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=[
                        "CHECKIN",
                        "CHECKIN_STREAK_BONUS",
                        "TOPIC_REWARD",
                        "REPLY_REWARD",
                        "FREE_FEED_RECEIVED",
                        "INVITE_REDEEM",
                        "ESCROW_FEE_DISCOUNT",
                        "ADMIN_ADJUST",
                    ]
                ),
                name="ledger_kind_valid",
            ),
        ]


class FreeFeed(models.Model):
    class TargetKind(models.TextChoices):
        TOPIC = "TOPIC", "主题"
        REPLY = "REPLY", "回复"

    giver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.RESTRICT, related_name="feeds_given"
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.RESTRICT, related_name="feeds_received"
    )
    target_kind = models.CharField(max_length=16, choices=TargetKind)
    target_id = models.BigIntegerField()
    feed_date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "economy_free_feed"
        indexes = [
            models.Index(fields=["giver", "feed_date"], name="idx_feed_giver_date"),
            models.Index(fields=["target_kind", "target_id"], name="idx_feed_target"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["giver", "target_kind", "target_id"], name="uq_feed_giver_target"
            ),
            models.CheckConstraint(
                condition=~models.Q(giver=models.F("recipient")), name="feed_no_self_reward"
            ),
            models.CheckConstraint(
                condition=models.Q(target_kind__in=["TOPIC", "REPLY"]), name="feed_target_valid"
            ),
        ]
