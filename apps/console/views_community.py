"""Community governance, economy, escrow policy, media, and operation views for /console/."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from apps.accounts.models import SecurityEvent, User
from apps.accounts.services import (
    admin_force_logout_user,
    admin_set_account_status,
    admin_set_superuser_flag,
)
from apps.discussions.models import Reply, Topic
from apps.economy.models import LedgerEntry, Wallet
from apps.economy.services import (
    CHECKIN_MAX_AMOUNT,
    CHECKIN_MIN_AMOUNT,
    CHECKIN_STREAK_BONUS,
    DAILY_REPLY_REWARD_LIMIT,
    DAILY_TOPIC_REWARD_LIMIT,
    INVITE_REDEEM_30D_LIMIT,
    INVITE_REDEEM_COST,
    INVITE_REDEEM_MIN_LEVEL,
    LEVEL_TABLE,
    EconomyError,
    admin_adjust_wallet,
)
from apps.escrow.fees import FEE_TIERS
from apps.escrow.models import EscrowOrder, EscrowPolicyVersion
from apps.escrow.services import (
    get_active_escrow_policy,
    is_escrow_custody_enabled,
    publish_escrow_policy_version,
)
from apps.lotteries.models import Lottery
from apps.media.images import MAX_UPLOAD_BYTES
from apps.media.models import Asset
from apps.moderation.models import Report, RoleGrant
from apps.moderation.services import (
    ReportAlreadyClosed,
    admin_move_topic_node,
    admin_set_reply_visibility,
    admin_set_site_role,
    admin_set_topic_visibility,
    control_topic,
    restore_report_target,
    review_report,
    set_node_moderator,
)
from apps.nodes.models import Group, Node
from apps.nodes.services import save_node, save_node_group
from apps.siteconfig.models import ChangeLog, CommunityDirectoryItem, SiteAnnouncement
from apps.siteconfig.secrets import inspect_secret

from .diagnostics import run_storage_diagnostic
from .security import (
    console_budget,
    console_context,
    console_required,
    rate_limit_response,
    verify_sensitive_post,
)


@require_safe
@never_cache
@console_required()
def users_list(request):
    q = (request.GET.get("q") or "").strip()
    status_filter = (request.GET.get("status") or "").strip()
    role_filter = (request.GET.get("role") or "").strip()

    qs = (
        User.objects.select_related("economy_wallet", "profile")
        .order_by("-date_joined", "-pk")
    )
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(email__icontains=q))
    if status_filter in User.Status.values:
        qs = qs.filter(status=status_filter)
    if role_filter == "superuser":
        qs = qs.filter(is_superuser=True)
    elif role_filter == "grant":
        granted_ids = RoleGrant.objects.filter(revoked_at__isnull=True).values_list(
            "user_id", flat=True
        )
        qs = qs.filter(pk__in=granted_ids)

    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(
        request,
        "console/users.html",
        console_context(
            request,
            nav="users",
            page=page,
            q=q,
            status_filter=status_filter,
            role_filter=role_filter,
            status_choices=User.Status.choices,
        ),
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def user_detail(request, user_id: int):
    target = get_object_or_404(User.objects.select_related("profile", "economy_wallet"), pk=user_id)
    feedback = None
    status = 200

    if request.method == "POST":
        allowed, code = console_budget(request, "user-admin", limit=25)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            action = request.POST.get("action") or ""
            reason = request.POST.get("reason") or ""
            try:
                if action in {"suspend", "activate"}:
                    new_st = (
                        User.Status.SUSPENDED if action == "suspend" else User.Status.ACTIVE
                    )
                    admin_set_account_status(
                        actor_id=request.user.pk,
                        target_user_id=target.pk,
                        status=new_st,
                        reason=reason,
                    )
                    _status_zh = "已停用" if new_st == User.Status.SUSPENDED else "正常"
                    feedback = {"ok": True, "message": f"成员账号状态已调整为：{_status_zh}。"}
                elif action == "force_logout":
                    admin_force_logout_user(
                        actor_id=request.user.pk, target_user_id=target.pk, reason=reason
                    )
                    feedback = {"ok": True, "message": "已强制退出该成员在全部设备上的登录状态。"}
                elif action in {"grant_su", "revoke_su"}:
                    enabled = action == "grant_su"
                    admin_set_superuser_flag(
                        actor_id=request.user.pk,
                        target_user_id=target.pk,
                        enabled=enabled,
                        reason=reason,
                    )
                    feedback = {"ok": True, "message": "超级管理员权限已更新并立即生效。"}
                elif action in {"grant_site_role", "revoke_site_role"}:
                    role = request.POST.get("role") or ""
                    admin_set_site_role(
                        actor_id=request.user.pk,
                        user_id=target.pk,
                        role=role,
                        enabled=action == "grant_site_role",
                        reason=reason,
                    )
                    _role_zh = "全站管理员" if role == "ADMIN" else "全站版主"
                    feedback = {"ok": True, "message": f"{_role_zh}权限调整已生效。"}
                elif action in {"grant_node_mod", "revoke_node_mod"}:
                    node_id = int(request.POST.get("node_id") or 0)
                    set_node_moderator(
                        actor_id=request.user.pk,
                        user_id=target.pk,
                        node_id=node_id,
                        enabled=action == "grant_node_mod",
                    )
                    ChangeLog.objects.create(
                        actor=request.user,
                        subject="node_moderator",
                        old_values={"user_id": target.pk, "node_id": node_id},
                        new_values={
                            "user_id": target.pk,
                            "node_id": node_id,
                            "enabled": action == "grant_node_mod",
                        },
                        reason=(reason or "控制台调整版块版主权限")[:500],
                    )
                    feedback = {"ok": True, "message": "版块版主权限已更新。"}
                elif action == "adjust_wallet":
                    delta_d = int(request.POST.get("delta_drumsticks") or 0)
                    delta_e = int(request.POST.get("delta_experience") or 0)
                    idem = (
                        request.POST.get("idempotency_key") or ""
                    ).strip() or f"console:{uuid.uuid4().hex}"
                    admin_adjust_wallet(
                        actor=request.user,
                        target_user_id=target.pk,
                        delta_drumsticks=delta_d,
                        delta_experience=delta_e,
                        reason=reason,
                        idempotency_key=idem,
                    )
                    feedback = {"ok": True, "message": "鸡腿与经验余额已更新并记入操作日志。"}
                else:
                    status = 400
                    feedback = {"ok": False, "message": "未知的用户管理指令。"}
            except (ValidationError, PermissionDenied, EconomyError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    target.refresh_from_db()
    grants = list(
        RoleGrant.objects.select_related("node", "granted_by")
        .filter(user_id=target.pk, revoked_at__isnull=True)
        .order_by("scope_type", "pk")
    )
    sec_events = list(
        SecurityEvent.objects.filter(user_id=target.pk).order_by("-created_at", "-pk")[:15]
    )
    ledger = list(LedgerEntry.objects.filter(user_id=target.pk).order_by("-created_at", "-pk")[:15])
    nodes = list(Node.objects.order_by("sort_order", "name"))
    return render(
        request,
        "console/user_detail.html",
        console_context(
            request,
            nav="users",
            feedback=feedback,
            target=target,
            wallet=getattr(target, "economy_wallet", None),
            grants=grants,
            sec_events=sec_events,
            ledger=ledger,
            nodes=nodes,
            idem_token=f"console-{target.pk}-{uuid.uuid4().hex[:10]}",
        ),
        status=status,
    )


@require_safe
@never_cache
@console_required()
def economy_view(request):
    kind_filter = (request.GET.get("kind") or "").strip()
    qs = LedgerEntry.objects.select_related("user").order_by("-created_at", "-pk")
    if kind_filter in LedgerEntry.Kind.values:
        qs = qs.filter(kind=kind_filter)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    totals = Wallet.objects.aggregate(
        total_drumsticks=Sum("drumsticks"), total_exp=Sum("experience")
    )
    top_wallets = list(
        Wallet.objects.select_related("user").order_by("-drumsticks", "-experience")[:10]
    )
    return render(
        request,
        "console/economy.html",
        console_context(
            request,
            nav="economy",
            page=page,
            kind_filter=kind_filter,
            kinds=LedgerEntry.Kind.choices,
            totals=totals,
            top_wallets=top_wallets,
            level_table=LEVEL_TABLE,
            rules={
                "checkin_range": f"{CHECKIN_MIN_AMOUNT}–{CHECKIN_MAX_AMOUNT} 鸡腿",
                "streak_bonus": CHECKIN_STREAK_BONUS,
                "daily_topic_limit": DAILY_TOPIC_REWARD_LIMIT,
                "daily_reply_limit": DAILY_REPLY_REWARD_LIMIT,
                "invite_cost": INVITE_REDEEM_COST,
                "invite_min_level": INVITE_REDEEM_MIN_LEVEL,
                "invite_30d_limit": INVITE_REDEEM_30D_LIMIT,
            },
        ),
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def nodes_view(request):
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "nodes", limit=25)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            kind = request.POST.get("kind") or ""
            try:
                if kind == "group":
                    save_node_group(
                        actor_id=request.user.pk,
                        slug=request.POST.get("slug") or "",
                        name=request.POST.get("name") or "",
                        status=request.POST.get("status") or Group.Status.ACTIVE,
                        sort_order=int(request.POST.get("sort_order") or 0),
                        reason=request.POST.get("reason") or "",
                    )
                    feedback = {"ok": True, "message": "版块分组已保存。"}
                elif kind == "node":
                    save_node(
                        actor_id=request.user.pk,
                        slug=request.POST.get("slug") or "",
                        new_slug=request.POST.get("new_slug") or "",
                        group_id=int(request.POST.get("group_id") or 0),
                        name=request.POST.get("name") or "",
                        description=request.POST.get("description") or "",
                        status=request.POST.get("status") or Node.Status.ACTIVE,
                        sort_order=int(request.POST.get("sort_order") or 0),
                        reason=request.POST.get("reason") or "",
                    )
                    feedback = {"ok": True, "message": "讨论版块已保存。"}
                else:
                    status = 400
                    feedback = {"ok": False, "message": "未知的节点操作。"}
            except (ValidationError, PermissionDenied, IntegrityError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    groups = list(Group.objects.order_by("sort_order", "pk"))
    nodes = list(Node.objects.select_related("group").order_by("group__sort_order", "sort_order"))
    return render(
        request,
        "console/nodes.html",
        console_context(
            request,
            nav="nodes",
            feedback=feedback,
            groups=groups,
            nodes=nodes,
            group_statuses=Group.Status.choices,
            node_statuses=Node.Status.choices,
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def topics_view(request):
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "topics", limit=30)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            action = request.POST.get("action") or ""
            reason = (request.POST.get("reason") or "控制台主题治理操作").strip()
            raw_ids = request.POST.getlist("topic_ids")
            single_id = request.POST.get("topic_id")
            if single_id and single_id not in raw_ids:
                raw_ids.append(single_id)
            try:
                topic_ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
                if not topic_ids:
                    raise ValidationError("请选择至少一篇主题。")
                for tid in topic_ids:
                    if action in {"PIN_TOPIC", "UNPIN_TOPIC", "LOCK_TOPIC", "UNLOCK_TOPIC"}:
                        control_topic(
                            actor_id=request.user.pk, topic_id=tid, action=action, reason=reason
                        )
                    elif action in {"hide", "restore"}:
                        admin_set_topic_visibility(
                            actor_id=request.user.pk,
                            topic_id=tid,
                            visible=action == "restore",
                            reason=reason,
                        )
                    elif action == "move_node":
                        target_node_id = int(request.POST.get("target_node_id") or 0)
                        admin_move_topic_node(
                            actor_id=request.user.pk,
                            topic_id=tid,
                            target_node_id=target_node_id,
                            reason=reason,
                        )
                    else:
                        raise ValidationError("不支持的操作类型。")
                feedback = {"ok": True, "message": f"已完成 {len(topic_ids)} 篇主题的处理。"}
            except (ValidationError, PermissionDenied, IntegrityError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    q = (request.GET.get("q") or "").strip()
    kind_f = (request.GET.get("kind") or "").strip()
    status_f = (request.GET.get("status") or "").strip()
    node_f = (request.GET.get("node") or "").strip()

    qs = Topic.objects.select_related("author", "node").order_by("-created_at", "-pk")
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(author__username__icontains=q))
    if kind_f in Topic.Kind.values:
        qs = qs.filter(kind=kind_f)
    if status_f in Topic.Status.values:
        qs = qs.filter(status=status_f)
    if node_f.isdigit():
        qs = qs.filter(node_id=int(node_f))

    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    nodes = list(Node.objects.order_by("sort_order", "name"))
    return render(
        request,
        "console/topics.html",
        console_context(
            request,
            nav="topics",
            feedback=feedback,
            page=page,
            nodes=nodes,
            kinds=Topic.Kind.choices,
            statuses=Topic.Status.choices,
            q=q,
            kind_f=kind_f,
            status_f=status_f,
            node_f=node_f,
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def replies_view(request):
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "replies", limit=30)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            try:
                rid = int(request.POST.get("reply_id") or 0)
                action = request.POST.get("action") or ""
                reason = request.POST.get("reason") or "控制台回复治理"
                admin_set_reply_visibility(
                    actor_id=request.user.pk,
                    reply_id=rid,
                    visible=action == "restore",
                    reason=reason,
                )
                feedback = {"ok": True, "message": f"第 #{rid} 号回复状态已更新。"}
            except (ValidationError, PermissionDenied, IntegrityError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    q = (request.GET.get("q") or "").strip()
    status_f = (request.GET.get("status") or "").strip()
    qs = Reply.objects.select_related("author", "topic").order_by("-created_at", "-pk")
    if q:
        qs = qs.filter(Q(body_md__icontains=q) | Q(author__username__icontains=q))
    if status_f in Topic.Status.values:
        qs = qs.filter(status=status_f)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(
        request,
        "console/replies.html",
        console_context(
            request,
            nav="replies",
            feedback=feedback,
            page=page,
            q=q,
            status_f=status_f,
            statuses=Topic.Status.choices,
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def reports_view(request):
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "reports", limit=25)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            try:
                rep_id = int(request.POST.get("report_id") or 0)
                action = request.POST.get("action") or ""
                reason = request.POST.get("reason") or "控制台举报审核处置"
                if action in {"hide", "reject"}:
                    review_report(
                        actor_id=request.user.pk,
                        report_id=rep_id,
                        decision=action,
                        reason=reason,
                    )
                    feedback = {"ok": True, "message": f"举报 #{rep_id} 审核已办结。"}
                elif action == "restore":
                    restore_report_target(
                        actor_id=request.user.pk, report_id=rep_id, reason=reason
                    )
                    feedback = {"ok": True, "message": f"举报 #{rep_id} 关联内容已恢复显示。"}
                else:
                    raise ValidationError("未知审核操作。")
            except (ValidationError, PermissionDenied, ReportAlreadyClosed, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    st_filter = (request.GET.get("status") or "").strip()
    qs = Report.objects.select_related("reporter", "topic", "reply").order_by("-created_at", "-pk")
    if st_filter in Report.Status.values:
        qs = qs.filter(status=st_filter)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(
        request,
        "console/reports.html",
        console_context(
            request,
            nav="reports",
            feedback=feedback,
            page=page,
            st_filter=st_filter,
            report_statuses=Report.Status.choices,
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def escrow_view(request):
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "escrow-policy", limit=15)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            try:
                created = publish_escrow_policy_version(
                    actor=request.user,
                    reason=request.POST.get("reason") or "",
                    micro_fee_cents=int(request.POST.get("micro_fee_cents") or 500),
                    standard_rate_bps=int(request.POST.get("standard_rate_bps") or 250),
                    standard_min_cents=int(request.POST.get("standard_min_cents") or 600),
                    standard_max_cents=int(request.POST.get("standard_max_cents") or 5000),
                    large_rate_bps=int(request.POST.get("large_rate_bps") or 200),
                    large_min_cents=int(request.POST.get("large_min_cents") or 5000),
                    large_max_cents=int(request.POST.get("large_max_cents") or 18000),
                    enterprise_rate_bps=int(request.POST.get("enterprise_rate_bps") or 150),
                    enterprise_min_cents=int(request.POST.get("enterprise_min_cents") or 18000),
                    enterprise_max_cents=int(request.POST.get("enterprise_max_cents") or 30000),
                    lv3_discount_pct=int(request.POST.get("lv3_discount_pct") or 10),
                    lv5_discount_pct=int(request.POST.get("lv5_discount_pct") or 20),
                    advisory_yuan=int(request.POST.get("advisory_yuan") or 500),
                    default_inspection_hours=int(
                        request.POST.get("default_inspection_hours") or 48
                    ),
                    low_level_active_limit=int(request.POST.get("low_level_active_limit") or 2),
                    mid_level_active_limit=int(request.POST.get("mid_level_active_limit") or 5),
                    violation_window_days=int(request.POST.get("violation_window_days") or 90),
                )
                feedback = {
                    "ok": True,
                    "message": (
                        f"已发布第 v{created.version} 版担保交易规则"
                        "（已成交的历史订单继续沿用原规则）。"
                    ),
                }
            except (ValidationError, PermissionDenied, IntegrityError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    st_filter = (request.GET.get("status") or "").strip()
    q = (request.GET.get("q") or "").strip()
    orders_qs = EscrowOrder.objects.select_related(
        "topic", "seller", "buyer", "policy_version"
    ).order_by("-created_at", "-pk")
    if st_filter in EscrowOrder.Status.values:
        orders_qs = orders_qs.filter(status=st_filter)
    if q:
        orders_qs = orders_qs.filter(
            Q(order_no__icontains=q)
            | Q(seller__username__icontains=q)
            | Q(buyer__username__icontains=q)
        )
    page = Paginator(orders_qs, 20).get_page(request.GET.get("page"))
    active_policy = get_active_escrow_policy()
    policy_versions = list(
        EscrowPolicyVersion.objects.select_related("created_by").order_by("-version")[:10]
    )
    return render(
        request,
        "console/escrow.html",
        console_context(
            request,
            nav="escrow",
            feedback=feedback,
            page=page,
            st_filter=st_filter,
            q=q,
            statuses=EscrowOrder.Status.choices,
            active_policy=active_policy,
            policy_versions=policy_versions,
            fee_tiers=FEE_TIERS,
            escrow_custody_enabled=is_escrow_custody_enabled(),
        ),
        status=status,
    )


@require_safe
@never_cache
@console_required()
def lotteries_view(request):
    st_filter = (request.GET.get("status") or "").strip()
    qs = (
        Lottery.objects.select_related("topic", "host")
        .annotate(winner_total=Count("winners"))
        .order_by("-created_at", "-pk")
    )
    if st_filter in Lottery.Status.values:
        qs = qs.filter(status=st_filter)
    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    return render(
        request,
        "console/lotteries.html",
        console_context(
            request,
            nav="lotteries",
            page=page,
            st_filter=st_filter,
            statuses=Lottery.Status.choices,
        ),
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def media_view(request):
    feedback = None
    diag = None
    status = 200
    if request.method == "POST" and request.POST.get("action") == "scan_orphans":
        allowed, code = console_budget(request, "media-scan", limit=10)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            diag = run_storage_diagnostic(actor=request.user)
            feedback = {
                "ok": diag["ok"],
                "message": diag["summary"],
                "level": diag["level"],
                "level_label": diag["level_label"],
                "limitation": diag.get("limitation", ""),
            }

    purpose_f = (request.GET.get("purpose") or "").strip()
    qs = Asset.objects.select_related("owner").order_by("-created_at", "-pk")
    if purpose_f in Asset.Purpose.values:
        qs = qs.filter(purpose=purpose_f)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    r2_key = inspect_secret("R2_ACCESS_KEY_ID", category="INTEGRATION", label="R2 Access Key")
    r2_sec = inspect_secret("R2_SECRET_ACCESS_KEY", category="INTEGRATION", label="R2 Secret Key")
    return render(
        request,
        "console/media.html",
        console_context(
            request,
            nav="media",
            feedback=feedback,
            page=page,
            purpose_f=purpose_f,
            purposes=Asset.Purpose.choices,
            diag=diag,
            storage_info={
                "backend": getattr(settings, "MEDIA_STORAGE_BACKEND", ""),
                "r2_endpoint": getattr(settings, "R2_ENDPOINT_URL", ""),
                "r2_bucket": getattr(settings, "R2_BUCKET", ""),
                "r2_key_ready": r2_key.present,
                "r2_secret_ready": r2_sec.present,
                "max_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
                "allowed_formats": "JPEG, PNG, WEBP（统一剥离 EXIF 转为 PNG，<= 12MP）",
            },
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def announcements_view(request):
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "announcements", limit=20)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            action = request.POST.get("action") or "create"
            try:
                with transaction.atomic():
                    if action == "toggle":
                        ann = get_object_or_404(
                            SiteAnnouncement.objects.select_for_update(),
                            pk=int(request.POST.get("ann_id") or 0),
                        )
                        ann.is_active = not ann.is_active
                        ann.version += 1
                        ann.save(update_fields=["is_active", "version", "updated_at"])
                        ChangeLog.objects.create(
                            actor=request.user,
                            subject="announcement",
                            old_values={"id": ann.pk, "is_active": not ann.is_active},
                            new_values={
                                "id": ann.pk,
                                "is_active": ann.is_active,
                                "version": ann.version,
                            },
                            reason="控制台切换公告启用状态并递增版本",
                        )
                        feedback = {
                            "ok": True,
                            "message": f"公告 #{ann.pk} 状态已更新（v{ann.version}）。",
                        }
                    else:
                        title = (request.POST.get("title") or "").strip()
                        body_md = (request.POST.get("body_md") or "").strip()
                        level = request.POST.get("level") or SiteAnnouncement.Level.INFO
                        if not title or not body_md or level not in SiteAnnouncement.Level.values:
                            raise ValidationError("请完整填写公告标题、正文与级别。")
                        ann = SiteAnnouncement(
                            title=title,
                            body_md=body_md,
                            level=level,
                            show_banner=request.POST.get("show_banner") == "on",
                            show_modal=request.POST.get("show_modal") == "on",
                            is_active=request.POST.get("is_active") == "on",
                            created_by=request.user,
                        )
                        ann.full_clean()
                        ann.save()
                        ChangeLog.objects.create(
                            actor=request.user,
                            subject="announcement",
                            old_values={},
                            new_values={"id": ann.pk, "title": ann.title, "level": ann.level},
                            reason="控制台发布全站公告",
                        )
                        feedback = {"ok": True, "message": f"公告「{ann.title}」已发布。"}
            except (ValidationError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    items = list(
        SiteAnnouncement.objects.select_related("created_by").order_by("-updated_at", "-pk")
    )
    return render(
        request,
        "console/announcements.html",
        console_context(
            request,
            nav="announcements",
            feedback=feedback,
            items=items,
            levels=SiteAnnouncement.Level.choices,
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def directory_view(request):
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "directory", limit=25)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            action = request.POST.get("action") or "create"
            try:
                with transaction.atomic():
                    if action == "toggle":
                        item = get_object_or_404(
                            CommunityDirectoryItem.objects.select_for_update(),
                            pk=int(request.POST.get("item_id") or 0),
                        )
                        item.is_active = not item.is_active
                        item.save(update_fields=["is_active", "updated_at"])
                        ChangeLog.objects.create(
                            actor=request.user,
                            subject="directory_item",
                            old_values={"id": item.pk, "is_active": not item.is_active},
                            new_values={"id": item.pk, "is_active": item.is_active},
                            reason="控制台切换目录条目展示状态",
                        )
                        feedback = {"ok": True, "message": f"目录项 #{item.pk} 状态已更新。"}
                    else:
                        kind = request.POST.get("kind") or CommunityDirectoryItem.Kind.PARTNER
                        item = CommunityDirectoryItem(
                            kind=kind,
                            title=(request.POST.get("title") or "").strip(),
                            url=(request.POST.get("url") or "").strip(),
                            description=(request.POST.get("description") or "").strip(),
                            badge_text=(request.POST.get("badge_text") or "").strip(),
                            sort_order=int(request.POST.get("sort_order") or 0),
                            is_active=request.POST.get("is_active") == "on",
                        )
                        item.full_clean()
                        item.save()
                        ChangeLog.objects.create(
                            actor=request.user,
                            subject="directory_item",
                            old_values={},
                            new_values={"id": item.pk, "kind": item.kind, "title": item.title},
                            reason="控制台新增合作商家/友站条目",
                        )
                        feedback = {"ok": True, "message": f"已添加条目「{item.title}」。"}
            except (ValidationError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    items = list(CommunityDirectoryItem.objects.order_by("kind", "sort_order", "pk"))
    return render(
        request,
        "console/directory.html",
        console_context(
            request,
            nav="directory",
            feedback=feedback,
            items=items,
            kinds=CommunityDirectoryItem.Kind.choices,
        ),
        status=status,
    )
