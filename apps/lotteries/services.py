"""Domain services for comment-based community lotteries, drawing, and fulfillment."""

from __future__ import annotations

import logging
import random
import secrets

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.discussions.models import Reply, Topic
from apps.moderation.permissions import can_moderate_node
from apps.notifications.models import Notification
from apps.siteconfig.models import ChangeLog

from .models import Lottery, LotteryWinner

logger = logging.getLogger(__name__)


class LotteryError(Exception):
    """Domain validation or state transition failure for lotteries."""


def can_manage_lottery(user, lottery: Lottery) -> bool:
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return False
    if user.pk == lottery.host_id:
        return True
    return can_moderate_node(user, lottery.topic.node_id)


@transaction.atomic
def create_lottery_for_topic(
    *,
    topic: Topic,
    host_id: int,
    prize_title: str,
    prize_description: str = "",
    winner_count: int = 1,
    entry_mode: str = Lottery.EntryMode.COMMENT,
    entry_keyword: str = "",
    min_level: int = 0,
    exclude_host: bool = True,
    deduplicate_user: bool = True,
    draw_at,
) -> Lottery:
    clean_title = (prize_title or "").strip()
    if not clean_title:
        raise ValidationError("请填写抽奖奖品名称。")
    clean_desc = (prize_description or "").strip()[:600]
    mode = entry_mode or Lottery.EntryMode.COMMENT
    if mode not in Lottery.EntryMode.values:
        raise ValidationError("无效的抽奖参与方式。")
    clean_kw = (entry_keyword or "").strip()
    if mode == Lottery.EntryMode.KEYWORD and not clean_kw:
        raise ValidationError("选择口令抽奖时必须填写参与口令。")
    if mode == Lottery.EntryMode.COMMENT:
        clean_kw = ""
    if not 1 <= int(winner_count) <= 50:
        raise ValidationError("中奖名额需在 1 至 50 之间。")
    if not 0 <= int(min_level) <= 6:
        raise ValidationError("最低参与等级需在 Lv.0 至 Lv.6 之间。")
    if draw_at is None:
        raise ValidationError("请设置开奖时间。")
    return Lottery.objects.create(
        topic=topic,
        host_id=host_id,
        prize_title=clean_title[:120],
        prize_description=clean_desc,
        winner_count=int(winner_count),
        entry_mode=mode,
        entry_keyword=clean_kw[:60],
        min_level=int(min_level),
        exclude_host=bool(exclude_host),
        deduplicate_user=bool(deduplicate_user),
        draw_at=draw_at,
    )


def eligible_entries(lottery: Lottery) -> list[Reply]:
    """Return ordered list of qualifying published replies on the lottery topic."""
    replies = (
        Reply.objects.filter(
            topic_id=lottery.topic_id,
            status=Topic.Status.PUBLISHED,
            author__status=User.Status.ACTIVE,
        )
        .select_related("author", "author__profile", "author__economy_wallet")
        .order_by("floor_no", "pk")
    )
    keyword = (lottery.entry_keyword or "").strip().lower()
    seen_users: set[int] = set()
    pool: list[Reply] = []
    for reply in replies:
        if lottery.exclude_host and reply.author_id == lottery.host_id:
            continue
        wallet = getattr(reply.author, "economy_wallet", None)
        author_level = wallet.level if wallet is not None else 0
        if author_level < lottery.min_level:
            continue
        if lottery.entry_mode == Lottery.EntryMode.KEYWORD and keyword:
            if keyword not in (reply.body_md or "").lower():
                continue
        if lottery.deduplicate_user and reply.author_id in seen_users:
            continue
        seen_users.add(reply.author_id)
        pool.append(reply)
    return pool


def _notify_winner(*, lottery: Lottery, reply: Reply, rank: int, tag: str = "") -> None:
    Notification.objects.get_or_create(
        idempotency_key=f"lottery-won:{lottery.pk}:{reply.author_id}{tag}",
        defaults={
            "recipient_id": reply.author_id,
            "actor_id": lottery.host_id,
            "kind": "lottery.won",
            "topic_id": lottery.topic_id,
            "reply_id": reply.pk,
            "payload": {
                "prize_title": lottery.prize_title,
                "floor_no": reply.floor_no,
                "rank": rank,
            },
        },
    )


@transaction.atomic
def draw_lottery(lottery_id: int, *, actor_id: int | None = None) -> list[LotteryWinner]:
    lottery = (
        Lottery.objects.select_for_update()
        .select_related("topic", "host")
        .filter(pk=lottery_id)
        .first()
    )
    if lottery is None:
        raise LotteryError("抽奖活动不存在。")
    if lottery.status != Lottery.Status.OPEN:
        raise LotteryError("该抽奖已开奖或已取消，不能重复开奖。")
    if lottery.topic.status != Topic.Status.PUBLISHED:
        raise LotteryError("关联主题未处于公开状态，无法开奖。")

    pool = eligible_entries(lottery)
    # Deduplicate by author when picking winners even if pool kept multiple replies.
    unique_by_author: list[Reply] = []
    seen_winners: set[int] = set()
    for reply in pool:
        if reply.author_id not in seen_winners:
            seen_winners.add(reply.author_id)
            unique_by_author.append(reply)

    seed = secrets.token_hex(32)
    shuffled = list(unique_by_author)
    if shuffled:
        rng = random.Random(seed)
        rng.shuffle(shuffled)
    chosen = shuffled[: min(lottery.winner_count, len(shuffled))]

    now = timezone.now()
    created_winners: list[LotteryWinner] = []
    for idx, reply in enumerate(chosen, start=1):
        winner = LotteryWinner.objects.create(
            lottery=lottery,
            user_id=reply.author_id,
            reply_id=reply.pk,
            floor_no=reply.floor_no,
            rank=idx,
            claim_status=LotteryWinner.ClaimStatus.PENDING,
        )
        _notify_winner(lottery=lottery, reply=reply, rank=idx)
        created_winners.append(winner)

    lottery.status = Lottery.Status.DRAWN
    lottery.draw_seed = seed
    lottery.drawn_at = now
    lottery.drawn_by_id = actor_id
    lottery.save(update_fields=["status", "draw_seed", "drawn_at", "drawn_by"])

    ChangeLog.objects.create(
        actor_id=actor_id,
        subject="lottery_drawn",
        old_values={"lottery_id": lottery.pk, "status": Lottery.Status.OPEN},
        new_values={
            "lottery_id": lottery.pk,
            "topic_id": lottery.topic_id,
            "prize_title": lottery.prize_title,
            "eligible_count": len(unique_by_author),
            "winner_count": len(created_winners),
        },
        reason=(
            f"抽奖「{lottery.prize_title}」完成开奖"
            f"（有效参与 {len(unique_by_author)} 人，中奖 {len(created_winners)} 人）"
        ),
    )
    return created_winners


def draw_due_lotteries(limit: int = 20) -> int:
    """Automatically draw OPEN lotteries whose scheduled draw_at has passed."""
    due_ids = list(
        Lottery.objects.filter(
            status=Lottery.Status.OPEN,
            draw_at__lte=timezone.now(),
            topic__status=Topic.Status.PUBLISHED,
        )
        .order_by("draw_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    drawn = 0
    for lottery_id in due_ids:
        try:
            draw_lottery(lottery_id, actor_id=None)
            drawn += 1
        except LotteryError:
            continue
        except Exception:
            logger.exception("Auto-draw failed for lottery %s", lottery_id)
    return drawn


@transaction.atomic
def update_winner_fulfillment(
    lottery_id: int,
    winner_id: int,
    *,
    actor: User,
    claim_status: str,
    note: str = "",
) -> LotteryWinner:
    lottery = (
        Lottery.objects.select_for_update()
        .select_related("topic")
        .filter(pk=lottery_id)
        .first()
    )
    if lottery is None:
        raise LotteryError("抽奖活动不存在。")
    if not can_manage_lottery(actor, lottery):
        raise PermissionDenied()
    if claim_status not in (
        LotteryWinner.ClaimStatus.PENDING,
        LotteryWinner.ClaimStatus.FULFILLED,
    ):
        raise LotteryError("无效的发奖状态。")
    winner = LotteryWinner.objects.select_for_update().filter(pk=winner_id, lottery=lottery).first()
    if winner is None:
        raise LotteryError("中奖记录不存在。")
    if winner.claim_status == LotteryWinner.ClaimStatus.FORFEITED:
        raise LotteryError("已弃权补抽的记录不可改回。")
    winner.claim_status = claim_status
    winner.fulfillment_note = (note or "").strip()[:300]
    winner.save(update_fields=["claim_status", "fulfillment_note", "updated_at"])
    return winner


@transaction.atomic
def redraw_forfeited_winner(lottery_id: int, winner_id: int, *, actor: User) -> LotteryWinner:
    lottery = (
        Lottery.objects.select_for_update()
        .select_related("topic")
        .filter(pk=lottery_id)
        .first()
    )
    if lottery is None:
        raise LotteryError("抽奖活动不存在。")
    if not can_manage_lottery(actor, lottery):
        raise PermissionDenied()
    if lottery.status != Lottery.Status.DRAWN:
        raise LotteryError("仅已开奖活动支持补抽。")
    winner = LotteryWinner.objects.select_for_update().filter(pk=winner_id, lottery=lottery).first()
    if winner is None:
        raise LotteryError("中奖记录不存在。")
    if winner.claim_status == LotteryWinner.ClaimStatus.FORFEITED:
        raise LotteryError("该名额已弃权并处理。")

    existing_user_ids = set(
        LotteryWinner.objects.filter(lottery=lottery).values_list("user_id", flat=True)
    )
    remaining: list[Reply] = []
    seen_remaining: set[int] = set()
    for reply in eligible_entries(lottery):
        if reply.author_id in existing_user_ids or reply.author_id in seen_remaining:
            continue
        seen_remaining.add(reply.author_id)
        remaining.append(reply)

    if not remaining:
        raise LotteryError("没有符合条件且尚未中奖的候选参与人可供补抽。")

    winner.claim_status = LotteryWinner.ClaimStatus.FORFEITED
    if not winner.fulfillment_note:
        winner.fulfillment_note = "已标记弃权并触发补抽"
    winner.save(update_fields=["claim_status", "fulfillment_note", "updated_at"])

    replacement = secrets.SystemRandom().choice(remaining)
    next_rank = (
        LotteryWinner.objects.filter(lottery=lottery)
        .order_by("-rank")
        .values_list("rank", flat=True)
        .first()
        or 0
    ) + 1
    new_winner = LotteryWinner.objects.create(
        lottery=lottery,
        user_id=replacement.author_id,
        reply_id=replacement.pk,
        floor_no=replacement.floor_no,
        rank=next_rank,
        claim_status=LotteryWinner.ClaimStatus.PENDING,
        fulfillment_note=f"替补原 #{winner.floor_no} 楼弃权名额",
    )
    _notify_winner(lottery=lottery, reply=replacement, rank=next_rank, tag=":redraw")
    ChangeLog.objects.create(
        actor=actor,
        subject="lottery_redrawn",
        old_values={"forfeited_user_id": winner.user_id, "floor_no": winner.floor_no},
        new_values={"new_winner_user_id": replacement.author_id, "floor_no": replacement.floor_no},
        reason=f"抽奖「{lottery.prize_title}」对 #{winner.floor_no} 楼弃权名额执行顺延补抽",
    )
    return new_winner


@transaction.atomic
def cancel_lottery(lottery_id: int, *, actor: User, reason: str = "") -> Lottery:
    lottery = (
        Lottery.objects.select_for_update()
        .select_related("topic")
        .filter(pk=lottery_id)
        .first()
    )
    if lottery is None:
        raise LotteryError("抽奖活动不存在。")
    if not can_manage_lottery(actor, lottery):
        raise PermissionDenied()
    if lottery.status != Lottery.Status.OPEN:
        raise LotteryError("仅进行中的抽奖活动可取消。")
    clean_reason = (reason or "").strip() or "由发起人或版主取消活动"
    lottery.status = Lottery.Status.CANCELLED
    lottery.save(update_fields=["status"])
    ChangeLog.objects.create(
        actor=actor,
        subject="lottery_cancelled",
        old_values={"lottery_id": lottery.pk, "status": Lottery.Status.OPEN},
        new_values={"lottery_id": lottery.pk, "status": Lottery.Status.CANCELLED},
        reason=f"抽奖「{lottery.prize_title}」取消：{clean_reason}"[:500],
    )
    return lottery
