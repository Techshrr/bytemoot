"""Escrow hub, order detail workbench, fee calculator, and state transitions."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_safe
from redis.exceptions import RedisError

from apps.discussions.models import Topic
from apps.discussions.selectors import public_topics
from apps.economy.services import (
    ESCROW_DRUMSTICK_DISCOUNT_CENTS,
    ESCROW_DRUMSTICK_DISCOUNT_COST,
    get_or_create_wallet,
)
from apps.moderation.permissions import can_review
from common.rate_limit import auth_budget as _common_auth_budget

from .fees import FEE_TIERS
from .models import EscrowOrder
from .services import (
    EscrowError,
    accept_escrow_order,
    arbitrate_dispute,
    cancel_escrow_order,
    confirm_completion,
    confirm_deposit,
    create_escrow_order,
    is_escrow_custody_enabled,
    mark_delivered,
    open_dispute,
    user_trade_privilege_info,
)

ESCROW_STEPS = (
    (EscrowOrder.Status.PENDING_ACCEPT, "发起/待接单"),
    (EscrowOrder.Status.AWAITING_DEPOSIT, "待买家托管"),
    (EscrowOrder.Status.FUNDED, "已托管待交付"),
    (EscrowOrder.Status.DELIVERED, "交付验机中"),
    (EscrowOrder.Status.COMPLETED, "确认放款成交"),
)


@require_safe
@never_cache
def escrow_hub(request):
    privilege = user_trade_privilege_info(request.user)
    my_orders = []
    arbitration_orders = []
    wallet = None
    is_arbiter = False
    if request.user.is_authenticated:
        wallet = get_or_create_wallet(request.user.pk, lock=False)
        my_orders = list(
            EscrowOrder.objects.select_related("topic", "seller", "buyer")
            .filter(Q(buyer_id=request.user.pk) | Q(seller_id=request.user.pk))
            .order_by("-updated_at", "-pk")[:30]
        )
        is_arbiter = can_review(request.user)
        if is_arbiter:
            arbitration_orders = list(
                EscrowOrder.objects.select_related("topic", "seller", "buyer")
                .filter(
                    status__in=(
                        EscrowOrder.Status.AWAITING_DEPOSIT,
                        EscrowOrder.Status.DISPUTED,
                    )
                )
                .order_by("-updated_at", "-pk")[:30]
            )
    return render(
        request,
        "web/escrow_hub.html",
        {
            "fee_tiers": FEE_TIERS,
            "privilege": privilege,
            "my_orders": my_orders,
            "arbitration_orders": arbitration_orders,
            "wallet": wallet,
            "is_arbiter": is_arbiter,
            "drumstick_cost": ESCROW_DRUMSTICK_DISCOUNT_COST,
            "drumstick_discount_yuan": ESCROW_DRUMSTICK_DISCOUNT_CENTS // 100,
            "escrow_custody_enabled": is_escrow_custody_enabled(),
        },
    )


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def escrow_create(request, topic_id):
    if not request.user.is_authenticated:
        login_url = reverse("login")
        return redirect(f"{login_url}?next={reverse('topic-detail', args=[topic_id])}")
    try:
        if not _common_auth_budget(request, "escrow-create", limit=20):
            resp = HttpResponse("操作过于频繁，请稍后再试。", status=429)
            resp["Retry-After"] = "60"
            return resp
    except RedisError:
        return HttpResponse("服务暂不可用，请稍后再试。", status=503)

    topic = get_object_or_404(public_topics(), pk=topic_id)
    raw_amount = (request.POST.get("amount_yuan") or "").strip()
    try:
        amount_yuan = Decimal(raw_amount)
        amount_cents = int((amount_yuan * 100).to_integral_value())
    except (InvalidOperation, ValueError):
        request.session["escrow_feedback"] = {
            "ok": False,
            "message": "请输入合法的担保金额（例如 120.00）。",
        }
        return redirect("topic-detail", topic_id=topic.pk)

    fee_payer = request.POST.get("fee_payer") or EscrowOrder.FeePayer.BUYER
    try:
        inspection_hours = int(request.POST.get("inspection_hours") or 24)
    except ValueError:
        inspection_hours = 24
    use_drumsticks = request.POST.get("use_drumsticks") == "1"

    try:
        order = create_escrow_order(
            topic_id=topic.pk,
            initiator_id=request.user.pk,
            amount_cents=amount_cents,
            fee_payer=fee_payer,
            inspection_hours=inspection_hours,
            use_drumsticks=use_drumsticks,
        )
    except (EscrowError, PermissionDenied) as exc:
        msg = exc.message if isinstance(exc, EscrowError) else str(exc) or "无法创建担保订单。"
        request.session["escrow_feedback"] = {"ok": False, "message": msg}
        return redirect("topic-detail", topic_id=topic.pk)

    return redirect("escrow-detail", order_id=order.pk)


def _can_view_order(user, order: EscrowOrder) -> bool:
    if not user.is_authenticated:
        return False
    if user.pk in (order.buyer_id, order.seller_id):
        return True
    return can_review(user)


def _step_index(status: str) -> int:
    mapping = {
        EscrowOrder.Status.PENDING_ACCEPT: 0,
        EscrowOrder.Status.AWAITING_DEPOSIT: 1,
        EscrowOrder.Status.FUNDED: 2,
        EscrowOrder.Status.DELIVERED: 3,
        EscrowOrder.Status.COMPLETED: 4,
    }
    return mapping.get(status, -1)


@require_safe
@never_cache
def escrow_detail(request, order_id):
    if not request.user.is_authenticated:
        login_url = reverse("login")
        return redirect(f"{login_url}?next={reverse('escrow-detail', args=[order_id])}")
    order = get_object_or_404(
        EscrowOrder.objects.select_related(
            "topic", "topic__node", "seller", "seller__economy_wallet",
            "buyer", "buyer__economy_wallet", "arbiter", "violator",
        ),
        pk=order_id,
    )
    if not _can_view_order(request.user, order):
        raise Http404()
    events = list(order.events.select_related("actor").order_by("created_at", "id"))
    is_arbiter = can_review(request.user)
    expected_accept_actor = (
        order.buyer_id if order.topic.kind == Topic.Kind.TRADE_BUY else order.seller_id
    )
    feedback = request.session.pop("escrow_feedback", None)
    return render(
        request,
        "web/escrow_detail.html",
        {
            "order": order,
            "events": events,
            "steps": ESCROW_STEPS,
            "current_step": _step_index(order.status),
            "is_arbiter": is_arbiter,
            "is_buyer": request.user.pk == order.buyer_id,
            "is_seller": request.user.pk == order.seller_id,
            "can_accept": (
                order.status == EscrowOrder.Status.PENDING_ACCEPT
                and request.user.pk == expected_accept_actor
            ),
            "can_confirm_deposit": (
                order.status == EscrowOrder.Status.AWAITING_DEPOSIT and is_arbiter
            ),
            "can_deliver": (
                order.status == EscrowOrder.Status.FUNDED
                and request.user.pk == order.seller_id
            ),
            "can_complete": (
                order.status == EscrowOrder.Status.DELIVERED
                and request.user.pk == order.buyer_id
            ),
            "can_dispute": (
                order.status in (EscrowOrder.Status.FUNDED, EscrowOrder.Status.DELIVERED)
                and request.user.pk in (order.buyer_id, order.seller_id)
            ),
            "can_arbitrate": (order.status == EscrowOrder.Status.DISPUTED and is_arbiter),
            "can_cancel": (
                order.status
                in (EscrowOrder.Status.PENDING_ACCEPT, EscrowOrder.Status.AWAITING_DEPOSIT)
                and (request.user.pk in (order.buyer_id, order.seller_id) or is_arbiter)
            ),
            "feedback": feedback,
            "escrow_custody_enabled": is_escrow_custody_enabled(),
        },
    )


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def escrow_action(request, order_id):
    if not request.user.is_authenticated:
        return redirect("login")
    try:
        if not _common_auth_budget(request, "escrow-action", limit=30):
            resp = HttpResponse("操作过于频繁，请稍后再试。", status=429)
            resp["Retry-After"] = "60"
            return resp
    except RedisError:
        return HttpResponse("服务暂不可用，请稍后再试。", status=503)

    order = get_object_or_404(EscrowOrder, pk=order_id)
    if not _can_view_order(request.user, order):
        raise Http404()

    action = (request.POST.get("action") or "").strip()
    try:
        version = int(request.POST.get("version") or 0)
    except ValueError:
        version = 0

    try:
        if action == "accept":
            accept_escrow_order(order_id=order.pk, actor_id=request.user.pk, version=version)
            msg = "已确认接单条款，等待买家付款至托管账户。"
        elif action == "confirm_deposit":
            confirm_deposit(
                order_id=order.pk,
                arbiter_id=request.user.pk,
                version=version,
                note=request.POST.get("note", ""),
            )
            msg = "已核验付款到账，订单进入「资金已托管」阶段。"
        elif action == "deliver":
            mark_delivered(
                order_id=order.pk,
                seller_id=request.user.pk,
                version=version,
                delivery_summary=request.POST.get("delivery_summary", ""),
            )
            msg = "已标记交付，买家验机期倒计时已开始。"
        elif action == "complete":
            confirm_completion(
                order_id=order.pk,
                buyer_id=request.user.pk,
                version=version,
                note=request.POST.get("note", ""),
            )
            msg = "已确认收货并完成担保放款，交易正式成交。"
        elif action == "dispute":
            open_dispute(
                order_id=order.pk,
                actor_id=request.user.pk,
                version=version,
                reason=request.POST.get("reason", ""),
            )
            msg = "已提交争议仲裁申请，担保专员将介入核查处理。"
        elif action in ("arbitrate_release", "arbitrate_refund"):
            arbitrate_dispute(
                order_id=order.pk,
                arbiter_id=request.user.pk,
                version=version,
                decision="release" if action == "arbitrate_release" else "refund",
                note=request.POST.get("note", ""),
                violator_role=request.POST.get("violator_role", "NONE"),
            )
            msg = "已完成争议仲裁裁决并写入管理记录。"
        elif action == "cancel":
            cancel_escrow_order(
                order_id=order.pk,
                actor_id=request.user.pk,
                version=version,
                note=request.POST.get("note", ""),
            )
            msg = "担保订单已取消关闭。"
        else:
            request.session["escrow_feedback"] = {"ok": False, "message": "无效的操作请求。"}
            return redirect("escrow-detail", order_id=order.pk)
    except EscrowError as exc:
        request.session["escrow_feedback"] = {"ok": False, "message": exc.message}
        return redirect("escrow-detail", order_id=order.pk)
    except PermissionDenied as exc:
        request.session["escrow_feedback"] = {
            "ok": False,
            "message": str(exc) or "无权执行此操作。",
        }
        return redirect("escrow-detail", order_id=order.pk)

    request.session["escrow_feedback"] = {"ok": True, "message": msg}
    return redirect("escrow-detail", order_id=order.pk)
