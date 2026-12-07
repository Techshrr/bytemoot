"""Transactional community growth, daily check-in, drumsticks ledger, and privileges."""

from __future__ import annotations

import secrets
from datetime import datetime, time, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.invitations.services import issue_member_redeemed
from apps.siteconfig.models import RegistrationPolicy

from .models import FreeFeed, LedgerEntry, Wallet

# (level, min_experience, title, daily_free_feed_quota, privilege_summary)
LEVEL_TABLE = (
    (0, 0, "见习", 1, "基础发帖与回复、每日 1 次免费投喂"),
    (1, 50, "萌新", 2, "每日 2 次免费投喂、可设置登录/回复可见"),
    (2, 150, "正式", 3, "每日 3 次免费投喂、可设置最高 Lv.2 查看门槛"),
    (3, 400, "活跃", 4, "每日 4 次免费投喂、解锁鸡腿兑换社区邀请码"),
    (4, 1000, "资深", 5, "每日 5 次免费投喂、可设置最高 Lv.4 查看门槛"),
    (5, 2500, "核心", 6, "每日 6 次免费投喂、高信誉社区成员标识"),
    (6, 6000, "元老", 8, "每日 8 次免费投喂、最高 Lv.6 社区元老"),
)

DAILY_TOPIC_REWARD_LIMIT = 2
DAILY_TOPIC_REWARD_AMOUNT = 5
DAILY_REPLY_REWARD_LIMIT = 5
DAILY_REPLY_REWARD_AMOUNT = 2
CHECKIN_MIN_AMOUNT = 3
CHECKIN_MAX_AMOUNT = 10
CHECKIN_STREAK_BONUS = 5
INVITE_REDEEM_COST = 150
INVITE_REDEEM_MIN_LEVEL = 3
INVITE_REDEEM_30D_LIMIT = 2
ESCROW_DRUMSTICK_DISCOUNT_COST = 50
ESCROW_DRUMSTICK_DISCOUNT_CENTS = 500


class EconomyError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def level_for_experience(experience: int) -> int:
    exp = max(0, int(experience or 0))
    resolved = 0
    for lvl, threshold, _, _, _ in LEVEL_TABLE:
        if exp >= threshold:
            resolved = lvl
    return resolved


def level_meta(level: int) -> tuple[int, int, str, int, str]:
    idx = max(0, min(6, int(level or 0)))
    return LEVEL_TABLE[idx]


def level_progress(wallet: Wallet | None) -> dict:
    exp = wallet.experience if wallet is not None else 0
    lvl = wallet.level if wallet is not None else 0
    drumsticks = wallet.drumsticks if wallet is not None else 0
    _, current_floor, title, feed_quota, privileges = level_meta(lvl)
    if lvl >= 6:
        return {
            "level": 6,
            "title": title,
            "drumsticks": drumsticks,
            "experience": exp,
            "next_level": None,
            "next_threshold": current_floor,
            "needed_experience": 0,
            "progress_percent": 100,
            "daily_feed_quota": feed_quota,
            "privileges": privileges,
        }
    next_lvl, next_floor, _, _, _ = LEVEL_TABLE[lvl + 1]
    span = max(1, next_floor - current_floor)
    pct = max(0, min(100, int(((exp - current_floor) * 100) / span)))
    return {
        "level": lvl,
        "title": title,
        "drumsticks": drumsticks,
        "experience": exp,
        "next_level": next_lvl,
        "next_threshold": next_floor,
        "needed_experience": max(0, next_floor - exp),
        "progress_percent": pct,
        "daily_feed_quota": feed_quota,
        "privileges": privileges,
    }


def get_or_create_wallet(user_id: int, *, lock: bool = False) -> Wallet:
    if lock:
        wallet = Wallet.objects.select_for_update().filter(user_id=user_id).first()
        if wallet is not None:
            return wallet
        try:
            with transaction.atomic():
                Wallet.objects.create(user_id=user_id)
        except IntegrityError:
            pass
        return Wallet.objects.select_for_update().get(user_id=user_id)
    wallet, _ = Wallet.objects.get_or_create(user_id=user_id)
    return wallet


def _require_active_user(user_id: int, *, lock: bool = False) -> User:
    qs = User.objects.select_for_update() if lock else User.objects
    user = qs.filter(pk=user_id, status=User.Status.ACTIVE, is_active=True).first()
    if user is None:
        raise PermissionDenied("Active account required.")
    return user


def _apply_ledger(
    wallet: Wallet,
    *,
    kind: str,
    delta_drumsticks: int,
    delta_experience: int,
    idempotency_key: str,
    ref_type: str = "",
    ref_id: int | None = None,
    note: str = "",
) -> LedgerEntry | None:
    new_balance = wallet.drumsticks + delta_drumsticks
    new_exp = wallet.experience + delta_experience
    if new_balance < 0:
        raise EconomyError("INSUFFICIENT_DRUMSTICKS", "鸡腿余额不足。")
    if new_exp < 0:
        raise EconomyError("INVALID_EXPERIENCE", "经验值异常。")
    try:
        with transaction.atomic():
            entry = LedgerEntry.objects.create(
                user_id=wallet.user_id,
                kind=kind,
                delta_drumsticks=delta_drumsticks,
                delta_experience=delta_experience,
                balance_after=new_balance,
                ref_type=ref_type,
                ref_id=ref_id,
                note=note[:160],
                idempotency_key=idempotency_key,
            )
    except IntegrityError:
        return None
    wallet.drumsticks = new_balance
    wallet.experience = new_exp
    wallet.level = level_for_experience(new_exp)
    wallet.save(update_fields=["drumsticks", "experience", "level", "updated_at"])
    return entry


def _day_bounds(day):
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(day, time.min), tz)
    return start, start + timedelta(days=1)


@transaction.atomic
def perform_daily_checkin(*, user_id: int, today=None) -> dict:
    _require_active_user(user_id, lock=True)
    day = today or timezone.localdate()
    wallet = get_or_create_wallet(user_id, lock=True)
    if wallet.last_checkin_date == day:
        raise EconomyError("ALREADY_CHECKED_IN", "今日已完成签到，明天再来。")

    span = CHECKIN_MAX_AMOUNT - CHECKIN_MIN_AMOUNT + 1
    base_reward = secrets.randbelow(span) + CHECKIN_MIN_AMOUNT
    if wallet.last_checkin_date == day - timedelta(days=1):
        new_streak = wallet.checkin_streak + 1
    else:
        new_streak = 1

    entry = _apply_ledger(
        wallet,
        kind=LedgerEntry.Kind.CHECKIN,
        delta_drumsticks=base_reward,
        delta_experience=base_reward,
        idempotency_key=f"checkin:{user_id}:{day.isoformat()}",
        note=f"每日随机签到 +{base_reward} 鸡腿（第 {new_streak} 天）",
    )
    if entry is None:
        raise EconomyError("ALREADY_CHECKED_IN", "今日已完成签到，明天再来。")

    streak_bonus = 0
    if new_streak % 7 == 0:
        bonus_entry = _apply_ledger(
            wallet,
            kind=LedgerEntry.Kind.CHECKIN_STREAK_BONUS,
            delta_drumsticks=CHECKIN_STREAK_BONUS,
            delta_experience=CHECKIN_STREAK_BONUS,
            idempotency_key=f"checkin-streak:{user_id}:{day.isoformat()}",
            note=f"连续签到 {new_streak} 天加成 +{CHECKIN_STREAK_BONUS} 鸡腿",
        )
        if bonus_entry is not None:
            streak_bonus = CHECKIN_STREAK_BONUS

    wallet.checkin_streak = new_streak
    wallet.total_checkins += 1
    wallet.last_checkin_date = day
    wallet.save(
        update_fields=["checkin_streak", "total_checkins", "last_checkin_date", "updated_at"]
    )
    return {
        "base_reward": base_reward,
        "streak_bonus": streak_bonus,
        "total_awarded": base_reward + streak_bonus,
        "streak": wallet.checkin_streak,
        "drumsticks": wallet.drumsticks,
        "level": wallet.level,
    }


def award_topic_publish(*, user_id: int, topic_id: int, today=None) -> int:
    day = today or timezone.localdate()
    start, end = _day_bounds(day)
    wallet = get_or_create_wallet(user_id, lock=True)
    count = LedgerEntry.objects.filter(
        user_id=user_id,
        kind=LedgerEntry.Kind.TOPIC_REWARD,
        created_at__gte=start,
        created_at__lt=end,
    ).count()
    if count >= DAILY_TOPIC_REWARD_LIMIT:
        return 0
    entry = _apply_ledger(
        wallet,
        kind=LedgerEntry.Kind.TOPIC_REWARD,
        delta_drumsticks=DAILY_TOPIC_REWARD_AMOUNT,
        delta_experience=DAILY_TOPIC_REWARD_AMOUNT,
        idempotency_key=f"topic-reward:{topic_id}",
        ref_type="topic",
        ref_id=topic_id,
        note=f"发布公开主题奖励 +{DAILY_TOPIC_REWARD_AMOUNT} 鸡腿",
    )
    return DAILY_TOPIC_REWARD_AMOUNT if entry is not None else 0


def award_reply_publish(*, user_id: int, topic_author_id: int, reply_id: int, today=None) -> int:
    if user_id == topic_author_id:
        return 0
    day = today or timezone.localdate()
    start, end = _day_bounds(day)
    wallet = get_or_create_wallet(user_id, lock=True)
    count = LedgerEntry.objects.filter(
        user_id=user_id,
        kind=LedgerEntry.Kind.REPLY_REWARD,
        created_at__gte=start,
        created_at__lt=end,
    ).count()
    if count >= DAILY_REPLY_REWARD_LIMIT:
        return 0
    entry = _apply_ledger(
        wallet,
        kind=LedgerEntry.Kind.REPLY_REWARD,
        delta_drumsticks=DAILY_REPLY_REWARD_AMOUNT,
        delta_experience=DAILY_REPLY_REWARD_AMOUNT,
        idempotency_key=f"reply-reward:{reply_id}",
        ref_type="reply",
        ref_id=reply_id,
        note=f"参与评论互动奖励 +{DAILY_REPLY_REWARD_AMOUNT} 鸡腿",
    )
    return DAILY_REPLY_REWARD_AMOUNT if entry is not None else 0


@transaction.atomic
def give_free_feed(
    *, giver_id: int, recipient_id: int, target_kind: str, target_id: int, today=None
) -> dict:
    if target_kind not in (FreeFeed.TargetKind.TOPIC, FreeFeed.TargetKind.REPLY):
        raise ValidationError("Invalid feed target kind.")
    if giver_id == recipient_id:
        raise EconomyError("SELF_FEED_FORBIDDEN", "不能投喂自己发布的内容。")
    day = today or timezone.localdate()

    # Deterministic ascending lock order prevents deadlocks under concurrent feeds.
    for uid in sorted((giver_id, recipient_id)):
        _require_active_user(uid, lock=True)
        get_or_create_wallet(uid, lock=True)

    giver_wallet = Wallet.objects.get(user_id=giver_id)
    recipient_wallet = Wallet.objects.get(user_id=recipient_id)
    _, _, _, quota, _ = level_meta(giver_wallet.level)
    used_today = FreeFeed.objects.filter(giver_id=giver_id, feed_date=day).count()
    if used_today >= quota:
        raise EconomyError("FEED_QUOTA_EXHAUSTED", f"今日免费投喂额度（{quota} 次）已用完。")

    try:
        with transaction.atomic():
            FreeFeed.objects.create(
                giver_id=giver_id,
                recipient_id=recipient_id,
                target_kind=target_kind,
                target_id=target_id,
                feed_date=day,
            )
    except IntegrityError:
        raise EconomyError("ALREADY_FED", "你已投喂过该内容。") from None

    _apply_ledger(
        recipient_wallet,
        kind=LedgerEntry.Kind.FREE_FEED_RECEIVED,
        delta_drumsticks=1,
        delta_experience=1,
        idempotency_key=f"free-feed:{giver_id}:{target_kind}:{target_id}",
        ref_type=target_kind.lower(),
        ref_id=target_id,
        note="收到社区成员免费投喂 +1 鸡腿",
    )
    return {
        "quota": quota,
        "remaining": max(0, quota - used_today - 1),
        "recipient_drumsticks": recipient_wallet.drumsticks,
    }


@transaction.atomic
def redeem_invitation_with_drumsticks(*, user_id: int, cost: int = INVITE_REDEEM_COST) -> str:
    user = _require_active_user(user_id, lock=True)
    wallet = get_or_create_wallet(user_id, lock=True)
    policy = RegistrationPolicy.objects.filter(pk=1).first()
    invite_open = policy is not None and policy.mode == RegistrationPolicy.Mode.INVITE_ONLY
    if not invite_open and not user.is_superuser:
        raise EconomyError("NOT_INVITE_ONLY", "仅当站点处于「仅邀请注册」模式时支持兑换邀请码。")
    if wallet.level < INVITE_REDEEM_MIN_LEVEL and not user.is_superuser:
        raise EconomyError(
            "LEVEL_TOO_LOW",
            f"需要达到 Lv.{INVITE_REDEEM_MIN_LEVEL} 才能使用鸡腿兑换单次邀请码。",
        )
    window_start = timezone.now() - timedelta(days=30)
    recent_count = LedgerEntry.objects.filter(
        user_id=user_id,
        kind=LedgerEntry.Kind.INVITE_REDEEM,
        created_at__gte=window_start,
    ).count()
    if recent_count >= INVITE_REDEEM_30D_LIMIT:
        raise EconomyError("REDEEM_LIMIT_REACHED", "近 30 天最多兑换 2 枚邀请码。")
    if wallet.drumsticks < cost:
        raise EconomyError("INSUFFICIENT_DRUMSTICKS", f"需要 {cost} 鸡腿，当前余额不足。")

    raw_code = issue_member_redeemed(member=user, note=f"Lv.{wallet.level} member redeem")
    entry = _apply_ledger(
        wallet,
        kind=LedgerEntry.Kind.INVITE_REDEEM,
        delta_drumsticks=-cost,
        delta_experience=0,
        idempotency_key=f"invite-redeem:{user_id}:{timezone.now().timestamp():.6f}:{secrets.token_hex(4)}",
        ref_type="invitation",
        note=f"消耗 {cost} 鸡腿兑换单次社区邀请码",
    )
    if entry is None:
        raise EconomyError("REDEEM_FAILED", "兑换失败，请重试。")
    return raw_code


@transaction.atomic
def spend_drumsticks_for_escrow_fee(
    *, user_id: int, order_id: int, cost: int = ESCROW_DRUMSTICK_DISCOUNT_COST
) -> LedgerEntry | None:
    """Deduct drumsticks atomically for escrow fee discount without lowering EXP/level."""
    _require_active_user(user_id, lock=True)
    wallet = get_or_create_wallet(user_id, lock=True)
    return _apply_ledger(
        wallet,
        kind=LedgerEntry.Kind.ESCROW_FEE_DISCOUNT,
        delta_drumsticks=-cost,
        delta_experience=0,
        idempotency_key=f"escrow-fee-spend:{order_id}:{user_id}",
        ref_type="escrow_order",
        ref_id=order_id,
        note=f"消耗 {cost} 鸡腿抵扣担保交易手续费",
    )


@transaction.atomic
def refund_drumsticks_for_escrow_fee(
    *, user_id: int, order_id: int, cost: int = ESCROW_DRUMSTICK_DISCOUNT_COST
) -> LedgerEntry | None:
    """Refund drumsticks atomically if an escrow order is cancelled before funding."""
    _require_active_user(user_id, lock=True)
    wallet = get_or_create_wallet(user_id, lock=True)
    return _apply_ledger(
        wallet,
        kind=LedgerEntry.Kind.ESCROW_FEE_DISCOUNT,
        delta_drumsticks=cost,
        delta_experience=0,
        idempotency_key=f"escrow-fee-refund:{order_id}:{user_id}",
        ref_type="escrow_order",
        ref_id=order_id,
        note=f"担保单取消，退还 {cost} 鸡腿抵扣额度",
    )


def get_daily_summary(user_id: int, *, today=None) -> dict:
    day = today or timezone.localdate()
    start, end = _day_bounds(day)
    wallet = Wallet.objects.filter(user_id=user_id).first()
    progress = level_progress(wallet)

    entries = list(
        LedgerEntry.objects.filter(
            user_id=user_id,
            created_at__gte=start,
            created_at__lt=end,
        ).values("kind", "delta_drumsticks")
    )
    checkin_today = sum(
        e["delta_drumsticks"]
        for e in entries
        if e["kind"] in (LedgerEntry.Kind.CHECKIN, LedgerEntry.Kind.CHECKIN_STREAK_BONUS)
    )
    topic_entries = [e for e in entries if e["kind"] == LedgerEntry.Kind.TOPIC_REWARD]
    reply_entries = [e for e in entries if e["kind"] == LedgerEntry.Kind.REPLY_REWARD]
    feed_used = FreeFeed.objects.filter(giver_id=user_id, feed_date=day).count()
    checked_in = wallet is not None and wallet.last_checkin_date == day

    return {
        "wallet": wallet,
        "progress": progress,
        "checked_in": checked_in,
        "streak": wallet.checkin_streak if wallet is not None else 0,
        "total_checkins": wallet.total_checkins if wallet is not None else 0,
        "today_checkin_drumsticks": checkin_today,
        "today_topic_count": len(topic_entries),
        "today_topic_limit": DAILY_TOPIC_REWARD_LIMIT,
        "today_topic_drumsticks": sum(e["delta_drumsticks"] for e in topic_entries),
        "today_reply_count": len(reply_entries),
        "today_reply_limit": DAILY_REPLY_REWARD_LIMIT,
        "today_reply_drumsticks": sum(e["delta_drumsticks"] for e in reply_entries),
        "today_feed_used": feed_used,
        "today_feed_quota": progress["daily_feed_quota"],
        "today_feed_remaining": max(0, progress["daily_feed_quota"] - feed_used),
        "today_total_earned": sum(
            e["delta_drumsticks"] for e in entries if e["delta_drumsticks"] > 0
        ),
    }


def get_checkin_leaderboard(limit: int = 20):
    return list(
        Wallet.objects.select_related("user", "user__profile")
        .filter(user__status=User.Status.ACTIVE, user__is_active=True, total_checkins__gt=0)
        .order_by("-total_checkins", "-checkin_streak", "-drumsticks", "user_id")[:limit]
    )


def feed_counts_for_topic_page(topic_id: int, reply_ids: list[int]) -> tuple[int, dict[int, int]]:
    from django.db.models import Count, Q

    cond = Q(target_kind=FreeFeed.TargetKind.TOPIC, target_id=topic_id)
    if reply_ids:
        cond |= Q(target_kind=FreeFeed.TargetKind.REPLY, target_id__in=reply_ids)
    topic_count = 0
    reply_counts: dict[int, int] = {}
    for row in (
        FreeFeed.objects.filter(cond)
        .values("target_kind", "target_id")
        .annotate(total=Count("id"))
    ):
        if row["target_kind"] == FreeFeed.TargetKind.TOPIC:
            topic_count = row["total"]
        else:
            reply_counts[row["target_id"]] = row["total"]
    return topic_count, reply_counts


@transaction.atomic
def admin_adjust_wallet(
    *,
    actor: User,
    target_user_id: int,
    delta_drumsticks: int,
    delta_experience: int,
    reason: str,
    idempotency_key: str,
) -> LedgerEntry | None:
    """Superuser-only audited adjustment of drumsticks and/or EXP via the immutable ledger."""
    from apps.siteconfig.models import ChangeLog

    locked_actor = (
        User.objects.select_for_update()
        .filter(
            pk=getattr(actor, "pk", None),
            is_active=True,
            is_superuser=True,
            status=User.Status.ACTIVE,
        )
        .first()
    )
    if locked_actor is None:
        raise PermissionDenied("需要有效超级管理员。")
    clean_reason = (reason or "").strip() if isinstance(reason, str) else ""
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的账本调整原因。")
    if delta_drumsticks == 0 and delta_experience == 0:
        raise ValidationError("鸡腿或经验变更值不能同时为 0。")
    if abs(delta_drumsticks) > 100000 or abs(delta_experience) > 100000:
        raise ValidationError("单次账本变更额度超出安全上限（±100,000）。")

    _require_active_user(target_user_id, lock=True)
    wallet = get_or_create_wallet(target_user_id, lock=True)
    before = {
        "drumsticks": wallet.drumsticks,
        "experience": wallet.experience,
        "level": wallet.level,
    }
    entry = _apply_ledger(
        wallet,
        kind=LedgerEntry.Kind.ADMIN_ADJUST,
        delta_drumsticks=int(delta_drumsticks),
        delta_experience=int(delta_experience),
        idempotency_key=idempotency_key,
        ref_type="admin_adjust",
        ref_id=locked_actor.pk,
        note=f"[后台调整] {clean_reason[:130]}",
    )
    if entry is not None:
        ChangeLog.objects.create(
            actor=locked_actor,
            subject="economy_adjust",
            old_values={"user_id": target_user_id, **before},
            new_values={
                "user_id": target_user_id,
                "drumsticks": wallet.drumsticks,
                "experience": wallet.experience,
                "level": wallet.level,
            },
            reason=clean_reason,
        )
    return entry
