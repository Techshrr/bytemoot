"""Transactional escrow policy enforcement, state machine, notifications, and credit metrics."""

from __future__ import annotations

import secrets
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.discussions.models import Topic
from apps.economy.services import (
    EconomyError,
    get_or_create_wallet,
    refund_drumsticks_for_escrow_fee,
    spend_drumsticks_for_escrow_fee,
)
from apps.moderation.permissions import can_review
from apps.notifications.models import Notification, OutboxEvent
from apps.siteconfig.models import ChangeLog, SiteSettings

from .fees import calculate_escrow_fee
from .models import EscrowEvent, EscrowOrder, EscrowPolicyVersion, TradeListing

TRADE_KINDS = (
    Topic.Kind.TRADE_SELL,
    Topic.Kind.TRADE_BUY,
    Topic.Kind.TRADE_GROUP,
)
TRADE_ACTIVE_LIMIT_LOW = 2
TRADE_ACTIVE_LIMIT_MID = 5
VIOLATION_WINDOW_DAYS = 90


class EscrowError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def is_trade_kind(kind: str | None) -> bool:
    return (kind or "") in TRADE_KINDS


def is_escrow_custody_enabled() -> bool:
    """Actual funds custody remains closed until legal entity & payment compliance sign-off."""
    return bool(getattr(settings, "ESCROW_CUSTODY_ENABLED", False))


def _require_custody_enabled() -> None:
    if not is_escrow_custody_enabled():
        raise EscrowError(
            "CUSTODY_NOT_ENABLED",
            "实际资金托管功能尚未开放（需完成运营主体、托管协议与支付合规确认后由部署层启用）。",
        )


def get_active_escrow_policy(*, create_if_missing: bool = False) -> EscrowPolicyVersion | None:
    """Return active EscrowPolicyVersion, optionally creating baseline v1 inside transaction."""
    policy = EscrowPolicyVersion.objects.filter(is_active=True).order_by("-version").first()
    if policy is None and create_if_missing:
        latest = EscrowPolicyVersion.objects.order_by("-version").first()
        if latest is not None:
            latest.is_active = True
            latest.save(update_fields=["is_active"])
            return latest
        created, _ = EscrowPolicyVersion.objects.get_or_create(
            version=1, defaults={"is_active": True}
        )
        return created
    return policy


@transaction.atomic
def publish_escrow_policy_version(
    *,
    actor: User,
    reason: str,
    micro_fee_cents: int,
    standard_rate_bps: int,
    standard_min_cents: int,
    standard_max_cents: int,
    large_rate_bps: int,
    large_min_cents: int,
    large_max_cents: int,
    enterprise_rate_bps: int,
    enterprise_min_cents: int,
    enterprise_max_cents: int,
    lv3_discount_pct: int,
    lv5_discount_pct: int,
    advisory_yuan: int,
    default_inspection_hours: int,
    low_level_active_limit: int,
    mid_level_active_limit: int,
    violation_window_days: int,
) -> EscrowPolicyVersion:
    """Publish an immutable escrow fee/threshold policy version without mutating past orders."""
    locked_actor = User.objects.select_for_update().filter(
        pk=getattr(actor, "pk", None), is_active=True, is_superuser=True, status=User.Status.ACTIVE
    ).first()
    if locked_actor is None:
        raise PermissionDenied("需要有效超级管理员执行规则发布。")
    clean_reason = (reason or "").strip() if isinstance(reason, str) else ""
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的规则变更说明。")
    if standard_min_cents > standard_max_cents:
        raise ValidationError("常规档最低手续费不可大于封顶手续费。")
    if large_min_cents > large_max_cents:
        raise ValidationError("大额档最低手续费不可大于封顶手续费。")
    if enterprise_min_cents > enterprise_max_cents:
        raise ValidationError("超大额档最低手续费不可大于封顶手续费。")
    if lv3_discount_pct > 50 or lv5_discount_pct > 50 or lv5_discount_pct < lv3_discount_pct:
        raise ValidationError("等级折扣须在 0–50% 之间，且 Lv.5 折扣不可低于 Lv.3。")

    SiteSettings.objects.select_for_update().get_or_create(pk=1)
    latest = EscrowPolicyVersion.objects.select_for_update().order_by("-version").first()
    old_ver = latest.version if latest else 0
    next_ver = old_ver + 1
    candidate = EscrowPolicyVersion(
        version=next_ver,
        is_active=True,
        micro_fee_cents=micro_fee_cents,
        standard_rate_bps=standard_rate_bps,
        standard_min_cents=standard_min_cents,
        standard_max_cents=standard_max_cents,
        large_rate_bps=large_rate_bps,
        large_min_cents=large_min_cents,
        large_max_cents=large_max_cents,
        enterprise_rate_bps=enterprise_rate_bps,
        enterprise_min_cents=enterprise_min_cents,
        enterprise_max_cents=enterprise_max_cents,
        lv3_discount_pct=lv3_discount_pct,
        lv5_discount_pct=lv5_discount_pct,
        advisory_yuan=advisory_yuan,
        default_inspection_hours=default_inspection_hours,
        low_level_active_limit=low_level_active_limit,
        mid_level_active_limit=mid_level_active_limit,
        violation_window_days=violation_window_days,
        reason=clean_reason,
        created_by=locked_actor,
    )
    candidate.full_clean()
    EscrowPolicyVersion.objects.filter(is_active=True).update(is_active=False)
    candidate.save()
    created = candidate
    ChangeLog.objects.create(
        actor=locked_actor,
        subject="escrow_policy",
        old_values={"active_version": old_ver},
        new_values={
            "active_version": created.version,
            "micro_fee_cents": created.micro_fee_cents,
            "standard_rate_bps": created.standard_rate_bps,
            "large_rate_bps": created.large_rate_bps,
            "enterprise_rate_bps": created.enterprise_rate_bps,
            "default_inspection_hours": created.default_inspection_hours,
        },
        reason=clean_reason,
    )
    return created


def has_recent_escrow_violation(user_id: int) -> bool:
    policy = get_active_escrow_policy()
    days = int(policy.violation_window_days) if policy else VIOLATION_WINDOW_DAYS
    cutoff = timezone.now() - timedelta(days=days)
    return EscrowOrder.objects.filter(
        violator_id=user_id,
        updated_at__gte=cutoff,
    ).exists()


def _user_level(user_id: int) -> int:
    wallet = get_or_create_wallet(user_id, lock=False)
    return int(wallet.level or 0)


def _active_trade_topic_count(user_id: int, *, exclude_topic_id: int | None = None) -> int:
    qs = Topic.objects.filter(
        author_id=user_id,
        kind__in=TRADE_KINDS,
        status=Topic.Status.PUBLISHED,
        is_locked=False,
        resolution_status__in=(Topic.ResolutionStatus.OPEN, Topic.ResolutionStatus.IN_PROGRESS),
    )
    if exclude_topic_id is not None:
        qs = qs.exclude(pk=exclude_topic_id)
    return qs.count()


def evaluate_trade_posting_policy(
    *,
    user: User,
    kind: str,
    requested_mode: str = "",
    exclude_topic_id: int | None = None,
) -> tuple[str, str]:
    """Server-enforced level gating for trade topics per ADR-033 (Option A)."""
    if not is_trade_kind(kind):
        raise ValidationError("Not a trade topic kind.")

    req_mode = (requested_mode or "").strip()
    if req_mode and req_mode not in TradeListing.TradeMode.values:
        raise ValidationError("无效的交易担保方式。")

    if user.is_superuser:
        resolved = req_mode or TradeListing.TradeMode.OPTIONAL_ESCROW
        return resolved, ""

    level = _user_level(user.pk)
    recent_violation = has_recent_escrow_violation(user.pk)
    policy = get_active_escrow_policy()
    low_limit = int(policy.low_level_active_limit) if policy else TRADE_ACTIVE_LIMIT_LOW
    mid_limit = int(policy.mid_level_active_limit) if policy else TRADE_ACTIVE_LIMIT_MID

    if level < 1:
        if kind in (Topic.Kind.TRADE_SELL, Topic.Kind.TRADE_GROUP):
            raise ValidationError(
                "Lv.0 见习成员暂不可发布出售或拼车主题，请先签到互动升至 Lv.1，或发布受担保求购。"
            )
        return (
            TradeListing.TradeMode.MANDATORY_ESCROW,
            "Lv.0 新手求购需经站内担保托管",
        )

    if recent_violation:
        active_cnt = _active_trade_topic_count(user.pk, exclude_topic_id=exclude_topic_id)
        if active_cnt >= low_limit:
            raise ValidationError(
                f"存在近 90 天交易违约记录，"
                f"当前最多同时保留 {low_limit} 篇进行中交易主题。"
            )
        return (
            TradeListing.TradeMode.MANDATORY_ESCROW,
            "近 90 天存在交易争议违约记录，强制启用站内担保",
        )

    if level <= 2:
        active_cnt = _active_trade_topic_count(user.pk, exclude_topic_id=exclude_topic_id)
        if active_cnt >= low_limit:
            raise ValidationError(
                f"Lv.1–Lv.2 成员最多同时发布 {low_limit} 篇进行中交易主题。"
            )
        return (
            TradeListing.TradeMode.MANDATORY_ESCROW,
            f"Lv.{level} 等级发布交易默认强制站内担保",
        )

    if level <= 4:
        active_cnt = _active_trade_topic_count(user.pk, exclude_topic_id=exclude_topic_id)
        if active_cnt >= mid_limit:
            raise ValidationError(
                f"Lv.3–Lv.4 成员最多同时发布 {mid_limit} 篇进行中交易主题。"
            )

    resolved = req_mode or TradeListing.TradeMode.OPTIONAL_ESCROW
    return resolved, ""


def sync_trade_listing_for_topic(
    *,
    topic: Topic,
    trade_mode: str,
    price_cents: int = 0,
    currency: str = TradeListing.Currency.CNY,
    delivery_type: str = TradeListing.DeliveryType.OTHER,
    reason: str = "",
) -> TradeListing:
    if trade_mode not in TradeListing.TradeMode.values:
        trade_mode = TradeListing.TradeMode.OPTIONAL_ESCROW
    if currency not in TradeListing.Currency.values:
        currency = TradeListing.Currency.CNY
    if delivery_type not in TradeListing.DeliveryType.values:
        delivery_type = TradeListing.DeliveryType.OTHER
    safe_price = max(0, min(100_000_000, int(price_cents or 0)))
    listing, _ = TradeListing.objects.update_or_create(
        topic=topic,
        defaults={
            "trade_mode": trade_mode,
            "price_cents": safe_price,
            "currency": currency,
            "delivery_type": delivery_type,
            "escrow_required_reason": (reason or "")[:120],
        },
    )
    return listing


def user_trade_privilege_info(user: User | None) -> dict:
    if user is None or not getattr(user, "is_authenticated", False):
        return {
            "level": 0,
            "recent_violation": False,
            "can_sell_or_group": False,
            "can_direct_trade": False,
            "mandatory_escrow": True,
            "summary": "登录后查看你的交易权限与等级费率折扣。",
        }
    level = _user_level(user.pk)
    violation = False if user.is_superuser else has_recent_escrow_violation(user.pk)
    can_sell = user.is_superuser or level >= 1
    can_direct = user.is_superuser or (level >= 3 and not violation)
    mandatory = not can_direct
    if user.is_superuser:
        summary = "管理员模式：可执行担保核验、争议仲裁并自由配置交易模式。"
    elif level == 0:
        summary = "Lv.0 见习：仅可发受担保求购或参与回复；升至 Lv.1 解锁出售与拼车（强制担保）。"
    elif violation:
        summary = "账户存在近 90 天违约记录：当前所有交易主题均强制经站内担保完成。"
    elif level <= 2:
        summary = (
            f"Lv.{level} 权限：可发出售/求购/拼车（强制担保），"
            f"同时进行中限 {TRADE_ACTIVE_LIMIT_LOW} 笔。"
        )
    elif level <= 4:
        summary = f"Lv.{level} 权限：可自主选择直出或担保，担保手续费享 9 折（建议 ¥500+ 走担保）。"
    else:
        summary = f"Lv.{level} 权限：支持全部交易模式，担保手续费享 8 折与高信誉徽章展示。"
    return {
        "level": level,
        "recent_violation": violation,
        "can_sell_or_group": can_sell,
        "can_direct_trade": can_direct,
        "mandatory_escrow": mandatory,
        "summary": summary,
    }


def seller_credit_summary(user_id: int) -> dict:
    """Summarize seller trust stats on trade topic detail (only queried for TRADE_* topics)."""
    user = User.objects.select_related("economy_wallet").filter(pk=user_id).only(
        "pk", "date_joined", "status", "economy_wallet__level"
    ).first()
    if user is None:
        return {
            "joined_days": 0,
            "level": 0,
            "completed_escrows": 0,
            "active_escrows": 0,
            "recent_violations": 0,
            "total_trade_topics": 0,
        }
    joined_days = max(1, (timezone.now() - user.date_joined).days + 1)
    wallet = getattr(user, "economy_wallet", None)
    level = int(wallet.level) if wallet is not None else 0
    cutoff = timezone.now() - timedelta(days=VIOLATION_WINDOW_DAYS)
    completed = (
        EscrowOrder.objects.filter(seller_id=user_id, status=EscrowOrder.Status.COMPLETED).count()
        + EscrowOrder.objects.filter(buyer_id=user_id, status=EscrowOrder.Status.COMPLETED).count()
    )
    violations = EscrowOrder.objects.filter(violator_id=user_id, updated_at__gte=cutoff).count()
    trade_topics = Topic.objects.filter(
        author_id=user_id, kind__in=TRADE_KINDS, status=Topic.Status.PUBLISHED
    ).count()
    return {
        "joined_days": joined_days,
        "level": level,
        "completed_escrows": completed,
        "recent_violations": violations,
        "total_trade_topics": trade_topics,
    }


def _require_active_user(user_id: int, *, lock: bool = False) -> User:
    qs = User.objects.select_for_update() if lock else User.objects
    user = qs.filter(pk=user_id, status=User.Status.ACTIVE, is_active=True).first()
    if user is None:
        raise PermissionDenied("需要有效登录账户。")
    return user


def _notify_escrow_update(
    *,
    order: EscrowOrder,
    actor: User,
    action: str,
    note: str = "",
) -> None:
    recipients = []
    for party_id in (order.seller_id, order.buyer_id):
        if party_id and party_id != actor.pk and party_id not in recipients:
            recipients.append(party_id)
    if not recipients and order.buyer_id:
        recipients.append(order.buyer_id)
    status_label = order.get_status_display()
    for recipient_id in recipients:
        Notification.objects.create(
            recipient_id=recipient_id,
            actor_id=actor.pk,
            kind="escrow.updated",
            topic_id=order.topic_id,
            payload={
                "order_id": order.pk,
                "order_no": order.order_no,
                "status": order.status,
                "status_label": status_label,
                "action": action,
                "note": note[:180],
            },
            idempotency_key=f"escrow-notif:{order.pk}:v{order.version}:{recipient_id}",
        )
        OutboxEvent.objects.create(
            event_type="escrow.status_changed.v1",
            aggregate_type="escrow_order",
            aggregate_id=order.pk,
            payload={
                "recipient_id": recipient_id,
                "order_no": order.order_no,
                "topic_title": order.topic.title[:120],
                "status_label": status_label,
                "amount_display": order.amount_display,
                "note": note[:180],
            },
            idempotency_key=f"escrow-mail:{order.pk}:v{order.version}:{recipient_id}",
        )


def _new_order_no() -> str:
    day_part = timezone.now().strftime("%Y%m%d")
    return f"BM-ESC-{day_part}-{secrets.token_hex(3).upper()}"


def _lock_order(order_id: int, *, version: int) -> EscrowOrder:
    order = (
        EscrowOrder.objects.select_for_update()
        .select_related("topic", "seller", "buyer")
        .filter(pk=order_id)
        .first()
    )
    if order is None:
        raise EscrowError("ORDER_NOT_FOUND", "未找到对应的担保交易单。")
    if int(order.version) != int(version):
        raise EscrowError("VERSION_CONFLICT", "担保单状态已更新，请刷新页面后再试。")
    return order


@transaction.atomic
def create_escrow_order(
    *,
    topic_id: int,
    initiator_id: int,
    amount_cents: int,
    fee_payer: str = EscrowOrder.FeePayer.BUYER,
    inspection_hours: int = 24,
    use_drumsticks: bool = False,
) -> EscrowOrder:
    _require_custody_enabled()
    initiator = _require_active_user(initiator_id, lock=True)
    topic = (
        Topic.objects.select_for_update()
        .select_related("author")
        .filter(pk=topic_id, status=Topic.Status.PUBLISHED, is_locked=False)
        .first()
    )
    if topic is None or not is_trade_kind(topic.kind):
        raise EscrowError("INVALID_TOPIC", "该主题不支持发起站内担保交易。")
    if topic.resolution_status in (Topic.ResolutionStatus.COMPLETED, Topic.ResolutionStatus.SOLVED):
        raise EscrowError("TOPIC_CLOSED", "该交易主题已标记成交或结束。")
    if topic.author_id == initiator.pk:
        raise EscrowError("SELF_ESCROW_FORBIDDEN", "不能对自己的主题发起担保交易。")
    if EscrowOrder.objects.filter(
        topic_id=topic.pk, status__in=EscrowOrder.ACTIVE_STATUSES
    ).exists():
        raise EscrowError("ACTIVE_ORDER_EXISTS", "该主题已有进行中的担保订单。")

    try:
        safe_amount = int(amount_cents)
    except (TypeError, ValueError) as exc:
        raise EscrowError("INVALID_AMOUNT", "请输入合法的担保交易金额（至少 ¥1.00）。") from exc
    if safe_amount < 100 or safe_amount > 100_000_000:
        raise EscrowError("INVALID_AMOUNT", "担保金额需在 ¥1.00 至 ¥1,000,000 之间。")
    if fee_payer not in EscrowOrder.FeePayer.values:
        raise EscrowError("INVALID_FEE_PAYER", "无效的手续费承担方。")
    try:
        safe_hours = int(inspection_hours)
    except (TypeError, ValueError) as exc:
        raise EscrowError("INVALID_INSPECTION", "验机周期需在 1 至 168 小时之间。") from exc
    if not 1 <= safe_hours <= 168:
        raise EscrowError("INVALID_INSPECTION", "验机周期需在 1 至 168 小时之间。")

    # For TRADE_BUY (want-to-buy), topic author is the buyer and initiator is the seller.
    if topic.kind == Topic.Kind.TRADE_BUY:
        buyer_id, seller_id = topic.author_id, initiator.pk
    else:
        seller_id, buyer_id = topic.author_id, initiator.pk

    buyer_level = _user_level(buyer_id)
    seller_level = _user_level(seller_id)
    if fee_payer == EscrowOrder.FeePayer.BUYER:
        discount_level = buyer_level
    elif fee_payer == EscrowOrder.FeePayer.SELLER:
        discount_level = seller_level
    else:
        discount_level = max(buyer_level, seller_level)

    active_policy = get_active_escrow_policy(create_if_missing=True)
    breakdown = calculate_escrow_fee(
        amount_cents=safe_amount,
        payer_level=discount_level,
        use_drumsticks=bool(use_drumsticks),
        policy=active_policy,
    )

    order = EscrowOrder.objects.create(
        order_no=_new_order_no(),
        policy_version=active_policy,
        topic=topic,
        seller_id=seller_id,
        buyer_id=buyer_id,
        amount_cents=safe_amount,
        base_fee_cents=breakdown.base_fee_cents,
        discount_cents=breakdown.level_discount_cents,
        drumstick_discount_cents=breakdown.drumstick_discount_cents,
        drumsticks_spent=breakdown.drumsticks_spent,
        fee_cents=breakdown.final_fee_cents,
        fee_payer=fee_payer,
        status=EscrowOrder.Status.PENDING_ACCEPT,
        inspection_hours=safe_hours,
        expires_at=timezone.now() + timedelta(hours=24),
    )
    if breakdown.drumsticks_spent > 0:
        try:
            spend_drumsticks_for_escrow_fee(
                user_id=initiator.pk,
                order_id=order.pk,
                cost=breakdown.drumsticks_spent,
            )
        except EconomyError as exc:
            raise EscrowError("INSUFFICIENT_DRUMSTICKS", exc.message) from exc

    EscrowEvent.objects.create(
        order=order,
        actor=initiator,
        action=EscrowEvent.Action.CREATED,
        from_status="",
        to_status=order.status,
        note=f"发起担保交易，金额 {order.amount_display}，手续费 {order.fee_display}",
    )
    order.refresh_from_db()
    _notify_escrow_update(
        order=order,
        actor=initiator,
        action=EscrowEvent.Action.CREATED,
        note=f"{initiator.username} 发起了担保交易单 {order.order_no}（{order.amount_display}）",
    )
    return order


@transaction.atomic
def accept_escrow_order(*, order_id: int, actor_id: int, version: int) -> EscrowOrder:
    actor = _require_active_user(actor_id, lock=True)
    order = _lock_order(order_id, version=version)
    if order.status != EscrowOrder.Status.PENDING_ACCEPT:
        raise EscrowError("INVALID_STATE", "当前状态不可确认接单。")
    # Counterparty (topic author for normal trades, or buyer for TRADE_BUY when seller initiated)
    expected_actor = (
        order.buyer_id if order.topic.kind == Topic.Kind.TRADE_BUY else order.seller_id
    )
    if actor.pk != expected_actor:
        raise PermissionDenied("仅交易发布方可确认接单。")
    prev = order.status
    order.status = EscrowOrder.Status.AWAITING_DEPOSIT
    order.version += 1
    order.expires_at = timezone.now() + timedelta(hours=24)
    order.save(update_fields=["status", "version", "expires_at", "updated_at"])
    EscrowEvent.objects.create(
        order=order,
        actor=actor,
        action=EscrowEvent.Action.ACCEPTED,
        from_status=prev,
        to_status=order.status,
        note="交易发布方已确认担保条款，等待买家付款托管。",
    )
    _notify_escrow_update(order=order, actor=actor, action=EscrowEvent.Action.ACCEPTED)
    return order


@transaction.atomic
def confirm_deposit(
    *, order_id: int, arbiter_id: int, version: int, note: str = ""
) -> EscrowOrder:
    _require_custody_enabled()
    arbiter = _require_active_user(arbiter_id, lock=True)
    if not can_review(arbiter):
        raise PermissionDenied("仅担保专员/站点管理员可确认托管到账。")
    order = _lock_order(order_id, version=version)
    if order.status != EscrowOrder.Status.AWAITING_DEPOSIT:
        raise EscrowError("INVALID_STATE", "仅「待托管付款」订单可标记到账。")
    prev = order.status
    order.arbiter = arbiter
    order.status = EscrowOrder.Status.FUNDED
    order.version += 1
    order.expires_at = timezone.now() + timedelta(hours=48)
    order.save(update_fields=["arbiter", "status", "version", "expires_at", "updated_at"])
    Topic.objects.filter(pk=order.topic_id).update(
        resolution_status=Topic.ResolutionStatus.IN_PROGRESS, updated_at=timezone.now()
    )
    clean_note = (note or "").strip()[:300] or "担保专员核验款项已安全托管，请卖家按约定交付。"
    EscrowEvent.objects.create(
        order=order,
        actor=arbiter,
        action=EscrowEvent.Action.DEPOSIT_CONFIRMED,
        from_status=prev,
        to_status=order.status,
        note=clean_note,
    )
    _notify_escrow_update(
        order=order, actor=arbiter, action=EscrowEvent.Action.DEPOSIT_CONFIRMED, note=clean_note
    )
    return order


@transaction.atomic
def mark_delivered(
    *, order_id: int, seller_id: int, version: int, delivery_summary: str = ""
) -> EscrowOrder:
    seller = _require_active_user(seller_id, lock=True)
    order = _lock_order(order_id, version=version)
    if order.status != EscrowOrder.Status.FUNDED:
        raise EscrowError("INVALID_STATE", "仅「资金已托管」订单可执行交付。")
    if seller.pk != order.seller_id:
        raise PermissionDenied("仅卖家可标记交付。")
    summary = (delivery_summary or "").strip()
    if not summary:
        raise EscrowError("MISSING_SUMMARY", "请填写脱敏交付说明（切勿填入明文密码或邮箱凭据）。")
    prev = order.status
    order.status = EscrowOrder.Status.DELIVERED
    order.delivery_summary = summary[:300]
    order.version += 1
    order.expires_at = timezone.now() + timedelta(hours=order.inspection_hours)
    order.save(
        update_fields=["status", "delivery_summary", "version", "expires_at", "updated_at"]
    )
    EscrowEvent.objects.create(
        order=order,
        actor=seller,
        action=EscrowEvent.Action.DELIVERED,
        from_status=prev,
        to_status=order.status,
        note=(
            f"卖家已标记交付（验机期 {order.inspection_hours} 小时）："
            f"{order.delivery_summary[:180]}"
        ),
    )
    _notify_escrow_update(order=order, actor=seller, action=EscrowEvent.Action.DELIVERED)
    return order


@transaction.atomic
def confirm_completion(
    *, order_id: int, buyer_id: int, version: int, note: str = ""
) -> EscrowOrder:
    _require_custody_enabled()
    buyer = _require_active_user(buyer_id, lock=True)
    order = _lock_order(order_id, version=version)
    if order.status != EscrowOrder.Status.DELIVERED:
        raise EscrowError("INVALID_STATE", "仅「已交付验机中」订单可确认放款成交。")
    if buyer.pk != order.buyer_id:
        raise PermissionDenied("仅买家可确认收货并放款。")
    prev = order.status
    now = timezone.now()
    order.status = EscrowOrder.Status.COMPLETED
    order.completed_at = now
    order.version += 1
    order.resolution_note = (note or "").strip()[:300] or "买家验机无误，确认放款成交。"
    order.save(update_fields=["status", "completed_at", "version", "resolution_note", "updated_at"])
    Topic.objects.filter(pk=order.topic_id).update(
        resolution_status=Topic.ResolutionStatus.COMPLETED, updated_at=now
    )
    EscrowEvent.objects.create(
        order=order,
        actor=buyer,
        action=EscrowEvent.Action.COMPLETED,
        from_status=prev,
        to_status=order.status,
        note=order.resolution_note,
    )
    _notify_escrow_update(order=order, actor=buyer, action=EscrowEvent.Action.COMPLETED)
    return order


@transaction.atomic
def open_dispute(*, order_id: int, actor_id: int, version: int, reason: str) -> EscrowOrder:
    actor = _require_active_user(actor_id, lock=True)
    order = _lock_order(order_id, version=version)
    if order.status not in (EscrowOrder.Status.FUNDED, EscrowOrder.Status.DELIVERED):
        raise EscrowError("INVALID_STATE", "仅已托管或验机中订单支持发起争议仲裁。")
    if actor.pk not in (order.buyer_id, order.seller_id):
        raise PermissionDenied("仅订单买卖双方可发起争议。")
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 4:
        raise EscrowError("INVALID_REASON", "请至少填写 4 个字的争议原因说明。")
    prev = order.status
    order.status = EscrowOrder.Status.DISPUTED
    order.dispute_reason = clean_reason[:500]
    order.version += 1
    order.save(update_fields=["status", "dispute_reason", "version", "updated_at"])
    EscrowEvent.objects.create(
        order=order,
        actor=actor,
        action=EscrowEvent.Action.DISPUTED,
        from_status=prev,
        to_status=order.status,
        note=f"发起争议仲裁：{order.dispute_reason[:200]}",
    )
    _notify_escrow_update(
        order=order, actor=actor, action=EscrowEvent.Action.DISPUTED, note=order.dispute_reason
    )
    return order


@transaction.atomic
def arbitrate_dispute(
    *,
    order_id: int,
    arbiter_id: int,
    version: int,
    decision: str,
    note: str,
    violator_role: str = "NONE",
) -> EscrowOrder:
    _require_custody_enabled()
    arbiter = _require_active_user(arbiter_id, lock=True)
    if not can_review(arbiter):
        raise PermissionDenied("仅担保专员/站点管理员可执行争议仲裁。")
    order = _lock_order(order_id, version=version)
    if order.status != EscrowOrder.Status.DISPUTED:
        raise EscrowError("INVALID_STATE", "仅「争议仲裁中」订单可执行仲裁裁决。")
    if decision not in ("release", "refund"):
        raise EscrowError("INVALID_DECISION", "无效的仲裁裁决结果。")
    clean_note = (note or "").strip()
    if not clean_note:
        raise EscrowError("MISSING_NOTE", "请填写仲裁处理依据。")

    violator_id = None
    if violator_role == "SELLER":
        violator_id = order.seller_id
    elif violator_role == "BUYER":
        violator_id = order.buyer_id

    prev = order.status
    now = timezone.now()
    order.arbiter = arbiter
    order.violator_id = violator_id
    order.resolution_note = clean_note[:500]
    order.version += 1
    if decision == "release":
        order.status = EscrowOrder.Status.COMPLETED
        order.completed_at = now
        event_action = EscrowEvent.Action.ARBITRATED_RELEASE
        Topic.objects.filter(pk=order.topic_id).update(
            resolution_status=Topic.ResolutionStatus.COMPLETED, updated_at=now
        )
    else:
        order.status = EscrowOrder.Status.REFUNDED
        event_action = EscrowEvent.Action.ARBITRATED_REFUND
        Topic.objects.filter(pk=order.topic_id).update(
            resolution_status=Topic.ResolutionStatus.OPEN, updated_at=now
        )
    order.save(
        update_fields=[
            "arbiter",
            "violator",
            "resolution_note",
            "version",
            "status",
            "completed_at",
            "updated_at",
        ]
    )
    EscrowEvent.objects.create(
        order=order,
        actor=arbiter,
        action=event_action,
        from_status=prev,
        to_status=order.status,
        note=order.resolution_note,
    )
    ChangeLog.objects.create(
        actor=arbiter,
        subject="escrow_arbitrated",
        old_values={"status": prev},
        new_values={
            "order_no": order.order_no,
            "decision": decision,
            "violator": violator_role,
        },
        reason=order.resolution_note,
    )
    _notify_escrow_update(
        order=order, actor=arbiter, action=event_action, note=order.resolution_note
    )
    return order


@transaction.atomic
def cancel_escrow_order(
    *, order_id: int, actor_id: int, version: int, note: str = ""
) -> EscrowOrder:
    actor = _require_active_user(actor_id, lock=True)
    order = _lock_order(order_id, version=version)
    if order.status not in (
        EscrowOrder.Status.PENDING_ACCEPT,
        EscrowOrder.Status.AWAITING_DEPOSIT,
    ):
        raise EscrowError("INVALID_STATE", "资金已托管后不可直接取消，如有异常请发起争议。")
    if actor.pk not in (order.buyer_id, order.seller_id) and not can_review(actor):
        raise PermissionDenied("无权取消此担保单。")

    prev = order.status
    order.status = EscrowOrder.Status.CANCELLED
    order.resolution_note = (note or "").strip()[:300] or "交易双方协商或超时取消关闭。"
    order.version += 1
    order.save(update_fields=["status", "resolution_note", "version", "updated_at"])

    if order.drumsticks_spent > 0:
        initiator_id = (
            order.seller_id if order.topic.kind == Topic.Kind.TRADE_BUY else order.buyer_id
        )
        refund_drumsticks_for_escrow_fee(
            user_id=initiator_id,
            order_id=order.pk,
            cost=order.drumsticks_spent,
        )

    EscrowEvent.objects.create(
        order=order,
        actor=actor,
        action=EscrowEvent.Action.CANCELLED,
        from_status=prev,
        to_status=order.status,
        note=order.resolution_note,
    )
    _notify_escrow_update(
        order=order, actor=actor, action=EscrowEvent.Action.CANCELLED, note=order.resolution_note
    )
    return order
