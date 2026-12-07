"""Community hub, SVG avatar, RSS, directory, moderation log, and lottery views."""

from __future__ import annotations

import secrets
from datetime import timedelta
from email.utils import formatdate
from xml.sax.saxutils import escape

from django import forms
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe
from redis.exceptions import RedisError

from apps.accounts.models import Profile, User
from apps.console.security import (
    console_budget,
    console_required,
    rate_limit_response,
    verify_sensitive_post,
)
from apps.discussions.models import Reply, Topic
from apps.discussions.selectors import public_topics
from apps.economy.services import INVITE_REDEEM_COST, INVITE_REDEEM_MIN_LEVEL, level_progress
from apps.invitations.models import Invitation
from apps.lotteries.models import Lottery, LotteryWinner
from apps.lotteries.services import (
    LotteryError,
    can_manage_lottery,
    cancel_lottery,
    draw_lottery,
    eligible_entries,
    redraw_forfeited_winner,
    update_winner_fulfillment,
)
from apps.moderation.models import Action, RoleGrant
from apps.moderation.permissions import can_review
from apps.nodes.models import Node
from apps.nodes.selectors import public_nodes
from apps.siteconfig.models import (
    ChangeLog,
    CommunityDirectoryItem,
    RegistrationPolicy,
    SiteAnnouncement,
    SiteSettings,
)
from apps.web.avatars import render_cartoon_avatar_svg
from common.rate_limit import auth_budget as _common_auth_budget


def _auth_budget(request, scope, limit=12, window_seconds=60):
    return _common_auth_budget(request, scope, limit=limit, window_seconds=window_seconds)


class DirectoryItemForm(forms.Form):
    kind = forms.ChoiceField(label="分类", choices=CommunityDirectoryItem.Kind.choices)
    title = forms.CharField(label="名称 / 标题", max_length=80)
    url = forms.URLField(label="链接地址 (https://...)", max_length=512)
    badge_text = forms.CharField(label="角标标签（可选）", max_length=32, required=False)
    description = forms.CharField(label="简介说明", max_length=240, required=False)
    sort_order = forms.IntegerField(label="排序权重", initial=10, min_value=-1000, max_value=10000)


class AnnouncementForm(forms.Form):
    title = forms.CharField(label="公告标题", max_length=120)
    level = forms.ChoiceField(label="公告类型", choices=SiteAnnouncement.Level.choices)
    body_md = forms.CharField(
        label="公告内容（支持 Markdown）", max_length=8000, widget=forms.Textarea
    )
    show_banner = forms.BooleanField(label="首页顶部展示公告条", required=False, initial=True)
    show_modal = forms.BooleanField(
        label="首次访问自动弹出公告弹窗", required=False, initial=True
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def manage_announcements(request):
    form = AnnouncementForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "manage-announcements", limit=20)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            return HttpResponse(err_auth, status=403)
        action = request.POST.get("action", "create")
        if action in ("toggle", "bump", "delete"):
            ann = get_object_or_404(SiteAnnouncement, pk=request.POST.get("announcement_id"))
            with transaction.atomic():
                if action == "toggle":
                    ann.is_active = not ann.is_active
                    ann.save(update_fields=["is_active", "updated_at"])
                elif action == "bump":
                    ann.version += 1
                    ann.is_active = True
                    ann.show_modal = True
                    ann.save(update_fields=["version", "is_active", "show_modal", "updated_at"])
                else:
                    ann.delete()
                ChangeLog.objects.create(
                    actor=request.user,
                    subject="announcement_updated",
                    new_values={"action": action, "title": ann.title},
                    reason=f"全站公告变更（{action}）：{ann.title}",
                )
            return redirect("manage-announcements")
        status = 400
        if form.is_valid():
            with transaction.atomic():
                created = SiteAnnouncement.objects.create(
                    created_by=request.user,
                    **form.cleaned_data,
                )
                ChangeLog.objects.create(
                    actor=request.user,
                    subject="announcement_updated",
                    new_values={"action": "create", "title": created.title},
                    reason=f"发布新全站公告：{created.title}",
                )
            return redirect("manage-announcements")
    items = SiteAnnouncement.objects.order_by("-updated_at", "-id")
    return render(
        request,
        "web/manage_announcements.html",
        {"form": form, "items": items},
        status=status,
    )


@require_safe
def generated_avatar_svg(request, user_id):
    raw_seed = request.GET.get("s", "0")
    try:
        seed = max(0, min(int(raw_seed), 999_999_999))
    except (TypeError, ValueError):
        seed = 0
    svg = render_cartoon_avatar_svg(user_id=user_id, seed=seed)
    response = HttpResponse(svg, content_type="image/svg+xml; charset=utf-8")
    response["Cache-Control"] = "public, max-age=604800, immutable"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def reroll_avatar(request):
    if not request.user.is_authenticated:
        return redirect("login")
    try:
        allowed = _auth_budget(request, "avatar-reroll", limit=30)
    except RedisError:
        return redirect("edit-profile")
    if not allowed:
        return redirect("edit-profile")
    new_seed = secrets.randbelow(899_999) + 100_000
    Profile.objects.update_or_create(
        user=request.user,
        defaults={
            "display_name": getattr(getattr(request.user, "profile", None), "display_name", "")
            or request.user.username,
            "avatar_seed": new_seed,
            "avatar_asset": None,
        },
    )
    return redirect("edit-profile")


@require_safe
@never_cache
def featured_topics(request):
    topics = (
        public_topics()
        .select_related(None)
        .select_related("node", "author", "author__profile", "author__economy_wallet", "lottery")
        .annotate(
            author_is_admin=Exists(
                RoleGrant.objects.filter(
                    user_id=OuterRef("author_id"), revoked_at__isnull=True, role="ADMIN"
                )
            ),
            author_is_mod=Exists(
                RoleGrant.objects.filter(
                    user_id=OuterRef("author_id"), revoked_at__isnull=True, role="MODERATOR"
                )
            ),
            last_reply_username=Subquery(
                Reply.objects.filter(topic_id=OuterRef("pk"), status=Topic.Status.PUBLISHED)
                .order_by("-floor_no")
                .values("author__username")[:1]
            ),
        )
        .filter(
            kind__in=(
                Topic.Kind.BENCHMARK,
                Topic.Kind.GUIDE,
                Topic.Kind.ROUTE,
                Topic.Kind.LOTTERY,
            )
        )
        .order_by("-is_pinned", "-reply_count", "-last_activity_at", "-pk")[:30]
    )
    return render(
        request,
        "web/featured.html",
        {
            "topics": topics,
            "pinned_topics": public_topics()
            .select_related(
                "node", "author", "author__profile", "author__economy_wallet", "lottery"
            )
            .filter(is_pinned=True)
            .order_by("-last_activity_at", "-pk")[:10],
        },
    )


@require_safe
@never_cache
def public_moderation_log(request):
    actions = (
        Action.objects.select_related("actor", "topic")
        .order_by("-created_at", "-pk")[:40]
    )
    audit_events = (
        ChangeLog.objects.select_related("actor")
        .filter(
            subject__in=(
                "lottery_drawn",
                "lottery_redrawn",
                "lottery_cancelled",
                "escrow_arbitrated",
                "registration_policy_updated",
                "directory_updated",
                "announcement_updated",
            )
        )
        .order_by("-created_at", "-pk")[:30]
    )
    return render(
        request,
        "web/moderation_log.html",
        {
            "actions": actions,
            "audit_events": audit_events,
            "can_review_reports": can_review(request.user),
        },
    )


@require_safe
@never_cache
def invites_hub(request):
    policy = RegistrationPolicy.objects.filter(pk=1).first() or RegistrationPolicy()
    wallet = (
        getattr(request.user, "economy_wallet", None) if request.user.is_authenticated else None
    )
    progress = level_progress(wallet)
    my_invites = []
    if request.user.is_authenticated:
        my_invites = list(
            Invitation.objects.filter(issuer=request.user)
            .order_by("-created_at", "-pk")[:20]
        )
    return render(
        request,
        "web/invites.html",
        {
            "policy": policy,
            "progress": progress,
            "my_invites": my_invites,
            "redeem_cost": INVITE_REDEEM_COST,
            "redeem_min_level": INVITE_REDEEM_MIN_LEVEL,
        },
    )


@require_safe
@never_cache
def partners_directory(request):
    partners = list(
        CommunityDirectoryItem.objects.filter(
            is_active=True,
            kind__in=(CommunityDirectoryItem.Kind.PARTNER, CommunityDirectoryItem.Kind.PROMO),
        ).order_by("sort_order", "id")
    )
    promo_topics = list(
        public_topics()
        .select_related("node", "author", "author__profile", "author__economy_wallet")
        .filter(kind=Topic.Kind.PROMO)
        .order_by("-is_pinned", "-last_activity_at", "-pk")[:15]
    )
    return render(
        request,
        "web/partners.html",
        {"partners": partners, "promo_topics": promo_topics},
    )


@require_safe
@never_cache
def friend_links_directory(request):
    links = list(
        CommunityDirectoryItem.objects.filter(
            is_active=True, kind=CommunityDirectoryItem.Kind.FRIEND_LINK
        ).order_by("sort_order", "id")
    )
    return render(request, "web/links.html", {"links": links})


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def manage_directory(request):
    form = DirectoryItemForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "manage-directory", limit=20)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            return HttpResponse(err_auth, status=403)
        action = request.POST.get("action", "create")
        if action in ("toggle", "delete"):
            item = get_object_or_404(CommunityDirectoryItem, pk=request.POST.get("item_id"))
            with transaction.atomic():
                if action == "toggle":
                    item.is_active = not item.is_active
                    item.save(update_fields=["is_active", "updated_at"])
                else:
                    item.delete()
                ChangeLog.objects.create(
                    actor=request.user,
                    subject="directory_updated",
                    new_values={"action": action, "title": item.title},
                    reason=f"社区目录配置变更（{action}）：{item.title}",
                )
            return redirect("manage-directory")
        status = 400
        if form.is_valid():
            with transaction.atomic():
                created = CommunityDirectoryItem.objects.create(**form.cleaned_data)
                ChangeLog.objects.create(
                    actor=request.user,
                    subject="directory_updated",
                    new_values={"action": "create", "kind": created.kind, "title": created.title},
                    reason=f"新增社区目录条目：{created.title}",
                )
            return redirect("manage-directory")
    items = CommunityDirectoryItem.objects.order_by("kind", "sort_order", "id")
    return render(
        request,
        "web/manage_directory.html",
        {"form": form, "items": items},
        status=status,
    )


@require_safe
def static_about(request):
    node_count = public_nodes().count()
    topic_count = public_topics().count()
    member_count = User.objects.filter(status=User.Status.ACTIVE).count()
    return render(
        request,
        "web/about.html",
        {
            "node_count": node_count,
            "topic_count": topic_count,
            "member_count": member_count,
        },
    )


@require_safe
def static_terms(request):
    return render(request, "web/terms.html")


@require_safe
def static_privacy(request):
    return render(request, "web/privacy.html")


@require_safe
@never_cache
def rss_feed(request):
    """Serve RSS 2.0 XML containing ONLY publicly readable topics (excludes LOGIN/REPLY/LEVEL)."""
    site = SiteSettings.objects.filter(pk=1).first() or SiteSettings()
    topics = (
        public_topics()
        .filter(read_permission=Topic.ReadPermission.PUBLIC)
        .select_related("node", "author")
        .only("pk", "title", "created_at", "body_md", "node__name", "author__username")
        .order_by("-created_at", "-pk")[:25]
    )
    home_url = request.build_absolute_uri(reverse("home"))
    items_xml = []
    for topic in topics:
        link = request.build_absolute_uri(reverse("topic-detail", args=[topic.pk]))
        summary = " ".join((topic.body_md or "").split())[:220]
        pub_date = formatdate(topic.created_at.timestamp(), usegmt=True)
        items_xml.append(
            "<item>"
            f"<title>{escape(topic.title)}</title>"
            f"<link>{escape(link)}</link>"
            f"<guid isPermaLink=\"true\">{escape(link)}</guid>"
            f"<category>{escape(topic.node.name)}</category>"
            f"<pubDate>{escape(pub_date)}</pubDate>"
            f"<description>{escape(summary)}</description>"
            "</item>"
        )
    xml_body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel>'
        f"<title>{escape(site.site_name)}</title>"
        f"<link>{escape(home_url)}</link>"
        f"<description>{escape(site.site_description)}</description>"
        f"{''.join(items_xml)}"
        "</channel></rss>"
    )
    return HttpResponse(xml_body, content_type="application/rss+xml; charset=utf-8")


@require_safe
@never_cache
def lottery_hub(request):
    tab = request.GET.get("status", "all")
    qs = (
        Lottery.objects.select_related(
            "topic", "topic__node", "host", "host__profile", "host__economy_wallet"
        )
        .prefetch_related("winners__user")
        .filter(topic__status=Topic.Status.PUBLISHED)
    )
    if tab == "open":
        qs = qs.filter(status=Lottery.Status.OPEN)
    elif tab == "drawn":
        qs = qs.filter(status=Lottery.Status.DRAWN)
    elif tab == "mine" and request.user.is_authenticated:
        my_entry_topic_ids = Reply.objects.filter(
            author=request.user, status=Topic.Status.PUBLISHED
        ).values_list("topic_id", flat=True)
        qs = qs.filter(topic_id__in=my_entry_topic_ids) | qs.filter(host=request.user)
    else:
        tab = "all"
    qs = qs.order_by("status", "-created_at", "-pk")
    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    default_node = (
        public_nodes().filter(status=Node.Status.ACTIVE).order_by("sort_order", "pk").first()
    )
    return render(
        request,
        "web/lotteries.html",
        {
            "page": page,
            "active_tab": tab,
            "default_node": default_node,
        },
    )


@require_safe
@never_cache
def lottery_manage_list(request):
    if not request.user.is_authenticated:
        return redirect("login")
    if can_review(request.user):
        qs = Lottery.objects.all()
    else:
        qs = Lottery.objects.filter(host=request.user)
    lotteries = list(
        qs.select_related("topic", "topic__node", "host")
        .prefetch_related("winners__user")
        .order_by("-created_at", "-pk")[:40]
    )
    return render(
        request,
        "web/lottery_manage_list.html",
        {"lotteries": lotteries},
    )


@require_safe
@never_cache
def lottery_manage_detail(request, lottery_id):
    if not request.user.is_authenticated:
        return redirect("login")
    lottery = get_object_or_404(
        Lottery.objects.select_related("topic", "topic__node", "host", "drawn_by"),
        pk=lottery_id,
    )
    if not can_manage_lottery(request.user, lottery):
        raise PermissionDenied()
    entries = eligible_entries(lottery)
    winners = list(
        lottery.winners.select_related("user", "user__profile", "reply").order_by("rank")
    )
    feedback = request.session.pop("lottery_feedback", None)
    return render(
        request,
        "web/lottery_manage.html",
        {
            "lottery": lottery,
            "entries": entries,
            "winners": winners,
            "feedback": feedback,
            "now": timezone.now(),
        },
    )


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def lottery_draw_action(request, lottery_id):
    if not request.user.is_authenticated:
        return redirect("login")
    lottery = get_object_or_404(Lottery.objects.select_related("topic"), pk=lottery_id)
    if not can_manage_lottery(request.user, lottery):
        raise PermissionDenied()
    try:
        winners = draw_lottery(lottery.pk, actor_id=request.user.pk)
    except LotteryError as exc:
        request.session["lottery_feedback"] = {"ok": False, "text": str(exc)}
    else:
        request.session["lottery_feedback"] = {
            "ok": True,
            "text": f"开奖完成！共抽出 {len(winners)} 位中奖成员并已发送站内中奖通知。",
        }
    return redirect("lottery-manage-detail", lottery_id=lottery.pk)


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def lottery_winner_update(request, lottery_id, winner_id):
    if not request.user.is_authenticated:
        return redirect("login")
    claim_status = request.POST.get("claim_status", LotteryWinner.ClaimStatus.FULFILLED)
    note = request.POST.get("note", "")
    try:
        update_winner_fulfillment(
            lottery_id, winner_id, actor=request.user, claim_status=claim_status, note=note
        )
    except LotteryError as exc:
        request.session["lottery_feedback"] = {"ok": False, "text": str(exc)}
    else:
        request.session["lottery_feedback"] = {"ok": True, "text": "已更新中奖人发奖状态与备注。"}
    return redirect("lottery-manage-detail", lottery_id=lottery_id)


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def lottery_winner_redraw(request, lottery_id, winner_id):
    if not request.user.is_authenticated:
        return redirect("login")
    try:
        new_winner = redraw_forfeited_winner(lottery_id, winner_id, actor=request.user)
    except LotteryError as exc:
        request.session["lottery_feedback"] = {"ok": False, "text": str(exc)}
    else:
        request.session["lottery_feedback"] = {
            "ok": True,
            "text": (
                f"已标记弃权并顺延补抽 #{new_winner.floor_no} 楼"
                f"（@{new_winner.user.username}）。"
            ),
        }
    return redirect("lottery-manage-detail", lottery_id=lottery_id)


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def lottery_cancel_action(request, lottery_id):
    if not request.user.is_authenticated:
        return redirect("login")
    reason = request.POST.get("reason", "")
    try:
        cancel_lottery(lottery_id, actor=request.user, reason=reason)
    except LotteryError as exc:
        request.session["lottery_feedback"] = {"ok": False, "text": str(exc)}
    else:
        request.session["lottery_feedback"] = {
            "ok": True,
            "text": "抽奖活动已取消并写入公开管理记录。",
        }
    return redirect("lottery-manage-detail", lottery_id=lottery_id)


def _node_stats_cache_hint():
    return timedelta(minutes=5)
