from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import connection, transaction
from django.db.migrations import executor
from django.db.models import Count, Exists, F, OuterRef, Prefetch, Subquery, Window
from django.db.models.functions import Substr
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    JsonResponse,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe
from redis import Redis
from redis.exceptions import RedisError

from apps.accounts.closure import close_account
from apps.accounts.export import latest_export_state, start_account_export
from apps.accounts.login_code import LoginCodeError, request_login_code, verify_login_code
from apps.accounts.models import Profile, SecurityEvent, User
from apps.accounts.profiles import save_profile
from apps.accounts.recovery import queue_password_reset, reset_password
from apps.accounts.security_events import record_security_event
from apps.accounts.services import RegistrationError, RegistrationService
from apps.accounts.social_links import revoke_other_sessions
from apps.accounts.turnstile import needs_trade_turnstile, verify_turnstile_token
from apps.accounts.verification import (
    EmailVerificationError,
    confirm_email_verification,
    queue_verification_resend,
)
from apps.discussions.models import Reply, ReplyRevision, Topic, TopicRevision
from apps.discussions.selectors import public_topics
from apps.discussions.services import (
    EditConflict,
    can_edit,
    can_view_topic_content,
    delete_post,
    edit_post,
    publish_reply,
    publish_topic,
    update_topic_resolution,
)
from apps.economy.models import FreeFeed, LedgerEntry
from apps.economy.services import (
    INVITE_REDEEM_COST,
    INVITE_REDEEM_MIN_LEVEL,
    LEVEL_TABLE,
    EconomyError,
    feed_counts_for_topic_page,
    get_checkin_leaderboard,
    get_daily_summary,
    give_free_feed,
    level_progress,
    perform_daily_checkin,
    redeem_invitation_with_drumsticks,
)
from apps.escrow.models import EscrowOrder, TradeListing
from apps.escrow.services import (
    is_escrow_custody_enabled,
    is_trade_kind,
    seller_credit_summary,
    user_trade_privilege_info,
)
from apps.interactions.models import Bookmark, TopicFollow
from apps.interactions.services import (
    set_bookmarked,
    set_node_followed,
    set_topic_followed,
    visible_bookmarks,
    visible_node_follows,
)
from apps.invitations.errors import InvitationError
from apps.invitations.models import Invitation
from apps.invitations.services import issue, revoke
from apps.lotteries.models import Lottery
from apps.lotteries.services import (
    can_manage_lottery,
    create_lottery_for_topic,
    eligible_entries,
)
from apps.media.attachments import attach_image, visible_attachments
from apps.media.avatars import replace_avatar
from apps.media.models import Asset
from apps.media.storage import media_storage
from apps.moderation.models import Report, RoleGrant
from apps.moderation.permissions import accessible_reports, can_moderate_node, can_review
from apps.moderation.services import (
    ReportAlreadyClosed,
    control_topic,
    restore_report_target,
    review_report,
    submit_report,
)
from apps.nodes.models import Group, Node
from apps.nodes.selectors import public_alias_target, public_groups, public_nodes
from apps.notifications.inbox import visible_notifications
from apps.notifications.models import Notification
from apps.search.services import (
    MAX_QUERY_LENGTH,
    MAX_QUERY_TERMS,
    normalize_query,
    query_terms,
    search_topics,
)
from apps.siteconfig.indexing import indexing_enabled
from apps.siteconfig.models import RegistrationPolicy
from apps.siteconfig.runtime import effective_oauth_providers
from apps.siteconfig.services import PolicyConflict, update_registration_policy
from apps.web.client_address import client_address, client_network_key
from apps.web.context_processors import load_site_and_announcement
from apps.web.middleware import (
    is_active_superuser,
    is_maintenance_active,
    render_maintenance_response,
)
from apps.web.seo import (
    build_node_jsonld,
    build_profile_jsonld,
    build_topic_jsonld,
    build_website_jsonld,
)
from common.rate_limit import auth_budget as _common_auth_budget
from common.rate_limit import request_budget as _common_request_budget


class InvitationIssueForm(forms.Form):
    max_uses = forms.IntegerField(label="可用次数", min_value=1, max_value=1000, initial=1)
    expires_at = forms.DateTimeField(label="过期时间（UTC，可选）", required=False)
    bound_email = forms.EmailField(label="绑定邮箱（可选）", max_length=254, required=False)
    note = forms.CharField(label="备注", max_length=160, required=False)
    password = forms.CharField(
        label="当前密码", max_length=256, strip=False, widget=forms.PasswordInput,
    )


class InvitationRevokeForm(forms.Form):
    invitation_id = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    password = forms.CharField(max_length=256, strip=False, widget=forms.PasswordInput)


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters()
@csrf_protect
@sensitive_variables()
def manage_invitations(request):
    if not request.user.is_active or not request.user.is_superuser:
        raise PermissionDenied()
    status, message, issued = 200, None, None
    if request.method == "POST":
        action = request.POST.get("action")
        if action not in {"issue", "revoke"}:
            return HttpResponseBadRequest()
        form_class = InvitationIssueForm if action == "issue" else InvitationRevokeForm
        form = form_class(request.POST)
        status, message = 400, "请检查输入和当前密码。"
        try:
            allowed = _auth_budget(request, "invitation-management")
        except RedisError:
            allowed, status = False, 503
        if not allowed:
            status = 503 if status == 503 else 429
            message = "暂时无法提交，请稍后再试。"
        elif form.is_valid() and request.user.check_password(form.cleaned_data["password"]):
            data = form.cleaned_data.copy()
            del data["password"]
            try:
                if action == "issue":
                    data["bound_email"] = data["bound_email"] or None
                    issued = issue(actor=request.user, **data)
                    status, message = 201, None
                else:
                    revoke(actor=request.user, **data)
                    return redirect("manage-invitations")
            except (InvitationError, ValidationError):
                message = "无法完成邀请码操作，请检查设置。"
            except ImproperlyConfigured:
                status, message = 503, "邀请码服务暂不可用。"
    invites = Invitation.objects.order_by("-created_at", "-pk")
    page = Paginator(invites, 30).get_page(request.GET.get("page"))
    response = render(
        request, "web/manage_invitations.html",
        {"page": page, "form": InvitationIssueForm(), "message": message, "issued": issued},
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


class RegistrationPolicyForm(forms.Form):
    mode = forms.ChoiceField(
        label="注册模式",
        choices=[("CLOSED", "关闭"), ("INVITE_ONLY", "仅邀请"), ("OPEN", "开放")],
    )
    email_signup_enabled = forms.BooleanField(label="允许邮箱注册", required=False)
    google_signup_enabled = forms.BooleanField(label="允许首次使用 Google 注册", required=False)
    github_signup_enabled = forms.BooleanField(label="允许首次使用 GitHub 注册", required=False)
    reason = forms.CharField(label="变更原因", max_length=500)
    version = forms.IntegerField(min_value=1, max_value=2**63 - 1, widget=forms.HiddenInput)
    password = forms.CharField(
        label="当前密码", max_length=256, strip=False, widget=forms.PasswordInput,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("password")
@csrf_protect
def manage_registration(request):
    if not request.user.is_active or not request.user.is_superuser:
        raise PermissionDenied()
    policy = get_object_or_404(RegistrationPolicy, pk=1)
    form = RegistrationPolicyForm(
        request.POST if request.method == "POST" else None,
        initial={
            "mode": policy.mode, "email_signup_enabled": policy.email_signup_enabled,
            "google_signup_enabled": policy.google_signup_enabled,
            "github_signup_enabled": policy.github_signup_enabled,
            "version": policy.version,
        },
    )
    status = 200
    if request.method == "POST":
        status = 400
        if form.is_valid():
            try:
                allowed = _auth_budget(request, "registration-policy")
            except RedisError:
                allowed, status = False, 503
            if not allowed:
                status = 503 if status == 503 else 429
                form.add_error(None, "暂时无法提交，请稍后再试。")
            elif not request.user.check_password(form.cleaned_data["password"]):
                form.add_error("password", "密码不正确。")
            else:
                data = form.cleaned_data
                try:
                    update_registration_policy(
                        actor=request.user, mode=data["mode"], reason=data["reason"],
                        email_signup_enabled=data["email_signup_enabled"],
                        google_signup_enabled=data["google_signup_enabled"],
                        github_signup_enabled=data["github_signup_enabled"],
                        expected_version=data["version"],
                    )
                except PolicyConflict:
                    status = 409
                    form.add_error(None, "设置已更新，请重新打开页面。")
                except ValidationError:
                    form.add_error(None, "请检查设置，启用第三方注册前需配置对应提供商。")
                else:
                    return redirect("manage-registration")
    response = render(
        request, "web/registration_policy.html", {"form": form, "policy": policy}, status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_safe
@never_cache
def avatar_image(request, asset_id):
    profile = get_object_or_404(
        Profile.objects.select_related("avatar_asset"),
        user__is_active=True, avatar_asset_id=asset_id,
        avatar_asset__status=Asset.Status.ACTIVE, avatar_asset__purpose=Asset.Purpose.AVATAR,
        avatar_asset__owner_id=F("user_id"), avatar_asset__mime_type="image/png",
    )
    return _image_response(profile.avatar_asset, "avatar.png")


def _image_response(asset, filename):
    try:
        stream = media_storage().get_stream(asset.storage_key)
    except FileNotFoundError:
        raise Http404() from None
    response = FileResponse(stream, content_type="image/png", filename=filename)
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_safe
@never_cache
def attachment_image(request, asset_id):
    link = get_object_or_404(
        visible_attachments().select_related(
            "asset", "topic__node__group", "reply__topic__node__group"
        ),
        asset_id=asset_id,
    )
    target_topic = link.topic or link.reply.topic
    if not can_view_topic_content(request.user, target_topic):
        raise Http404()
    return _image_response(link.asset, "attachment.png")


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def upload_attachment(request, topic_id, reply_id=None):
    if not request.user.is_authenticated:
        return redirect("login")
    topic = get_object_or_404(public_topics().select_related("node__group"), pk=topic_id)
    post = topic if reply_id is None else get_object_or_404(topic.replies, pk=reply_id)
    if not can_edit(post, topic, request.user.pk):
        raise PermissionDenied()
    try:
        allowed = _auth_budget(request, "attachment")
    except RedisError:
        return JsonResponse({"error": "暂时无法上传。"}, status=503)
    if not allowed:
        return JsonResponse({"error": "请稍后再试。"}, status=429, headers={"Retry-After": "60"})
    upload = request.FILES.get("image")
    if upload is None:
        return JsonResponse({"error": "请选择图片。"}, status=400)
    try:
        attach_image(
            user_id=request.user.pk, node_id=topic.node_id, topic_id=topic.pk,
            reply_id=reply_id, upload=upload,
        )
    except ValidationError as exc:
        return JsonResponse({"error": exc.messages[0]}, status=400)
    return redirect("topic-detail", topic_id=topic.pk)


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def upload_avatar(request):
    if not request.user.is_authenticated:
        return redirect("login")
    try:
        allowed = _auth_budget(request, "avatar")
    except RedisError:
        return JsonResponse({"error": "暂时无法上传。"}, status=503)
    if not allowed:
        return JsonResponse({"error": "请稍后再试。"}, status=429, headers={"Retry-After": "60"})
    upload = request.FILES.get("avatar")
    if upload is None:
        return JsonResponse({"error": "请选择图片。"}, status=400)
    try:
        replace_avatar(user_id=request.user.pk, upload=upload)
    except ValidationError as exc:
        return JsonResponse({"error": exc.messages[0]}, status=400)
    return redirect("member-profile", user_id=request.user.pk)


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("password")
@csrf_protect
def export_personal_data(request):
    if not request.user.is_authenticated:
        return redirect("login")
    status = 200
    if request.method == "POST":
        try:
            allowed = _auth_budget(request, "account-export")
        except RedisError:
            allowed, status = False, 503
        password = request.POST.get("password", "")
        if not allowed:
            status = 429 if status == 200 else status
        elif 0 < len(password) <= 256 and request.user.check_password(password):
            return StreamingHttpResponse(
                start_account_export(request.user), content_type="application/x-ndjson",
                headers={"Content-Disposition": 'attachment; filename="bytemoot-account.jsonl"'},
            )
        else:
            status = 400
    response = render(request, "web/account_export.html", {
        "status": status,
        "last_export": latest_export_state(request.user),
        "has_password": request.user.has_usable_password(),
    }, status=status)
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("password")
@csrf_protect
def close_own_account(request):
    if not request.user.is_authenticated:
        return redirect("login")
    if request.user.is_superuser:
        raise PermissionDenied()
    status, closed = 200, False
    if request.method == "POST":
        try:
            allowed = _auth_budget(request, "account-close")
        except RedisError:
            allowed, status = False, 503
        password = request.POST.get("password", "")
        if not allowed:
            status = 429 if status == 200 else status
        elif request.POST.get("confirm") != "yes" or not 0 < len(password) <= 256:
            status = 400
        else:
            try:
                close_account(user_id=request.user.pk, password=password)
            except ValidationError:
                status = 400
            else:
                logout(request)
                closed = True
    response = render(
        request,
        "web/account_close.html",
        {
            "status": status,
            "closed": closed,
            "has_password": (
                not closed
                and request.user.is_authenticated
                and request.user.has_usable_password()
            ),
        },
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("password")
@csrf_protect
def security_activity(request):
    if not request.user.is_authenticated:
        return redirect("login")
    status, message, revoked = 200, None, False
    if request.method == "POST":
        try:
            allowed = _auth_budget(request, "revoke-sessions")
        except RedisError:
            allowed, status = False, 503
        if not allowed:
            status = 429 if status == 200 else status
            message = "暂时无法提交，请稍后再试。"
        else:
            password = request.POST.get("password", "")
            if not 0 < len(password) <= 256:
                status, message = 400, "请检查当前密码。"
            else:
                try:
                    updated_user = revoke_other_sessions(
                        user_id=request.user.pk,
                        password=password,
                        address=client_address(request),
                    )
                except (ValidationError, PermissionDenied):
                    status, message = 400, "请检查当前密码。"
                else:
                    update_session_auth_hash(request, updated_user)
                    revoked = True
    events = SecurityEvent.objects.filter(
        user=request.user, expires_at__gt=timezone.now(),
    ).order_by("-created_at", "-pk")
    response = render(
        request,
        "web/security_activity.html",
        {
            "events": events[:30],
            "has_password": request.user.has_usable_password(),
            "message": message,
            "revoked": revoked,
        },
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


class ProfileForm(forms.Form):
    display_name = forms.CharField(label="昵称", max_length=40, required=False)
    bio = forms.CharField(label="简介", max_length=500, required=False, widget=forms.Textarea)
    website_url = forms.CharField(label="网站", max_length=2048, required=False)
    timezone = forms.CharField(label="时区", max_length=64)


@require_safe
@never_cache
def notifications(request):
    if not request.user.is_authenticated:
        return redirect("login")
    items = visible_notifications(request.user.pk)
    page = Paginator(items, 30).get_page(request.GET.get("page"))
    return render(request, "web/notifications.html", {"page": page})


def _is_hx(request):
    return request.headers.get("HX-Request") == "true"


def _hx_fragment(request, template_name, context, *, status=200):
    response = render(request, template_name, context, status=status)
    response["Cache-Control"] = "private, no-store"
    patch_vary_headers(response, ("HX-Request", "Cookie"))
    return response


def _hx_login_required():
    response = HttpResponse("请先登录后继续。", content_type="text/html; charset=utf-8", status=401)
    response["HX-Redirect"] = reverse("login")
    response["Cache-Control"] = "private, no-store"
    patch_vary_headers(response, ("HX-Request", "Cookie"))
    return response


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def read_notification(request, item_id):
    if not request.user.is_authenticated:
        return _hx_login_required() if _is_hx(request) else redirect("login")
    items = visible_notifications(request.user.pk)
    item = get_object_or_404(items, pk=item_id)
    now = timezone.now()
    items.filter(pk=item.pk, read_at__isnull=True).update(read_at=now)
    item.read_at = item.read_at or now
    if _is_hx(request):
        return _hx_fragment(request, "web/partials/notification_item.html", {"item": item})
    return redirect("notifications")


@require_safe
@never_cache
def search(request):
    no_db_site = {"site_name": "ByteMoot"}
    raw_query = request.GET.get("q", "").strip()
    query = normalize_query(raw_query) if len(raw_query) <= MAX_QUERY_LENGTH else raw_query
    if len(query) > MAX_QUERY_LENGTH:
        return render(
            request, "web/search.html", {"too_long": True, "site": no_db_site}, status=400,
        )
    if "\x00" in query:
        return render(
            request,
            "web/search.html",
            {"error": "关键词包含无效字符。", "site": no_db_site},
            status=400,
        )
    if len(query_terms(query)) > MAX_QUERY_TERMS:
        return render(
            request,
            "web/search.html",
            {
                "error": f"关键词过多，请精简至 {MAX_QUERY_TERMS} 个词以内。",
                "site": no_db_site,
            },
            status=400,
        )
    if query:
        subjects = [f"ip:{client_network_key(client_address(request))}"]
        if request.user.is_authenticated:
            subjects.append(f"account:{request.user.pk}")
        try:
            if not _request_budget("search", subjects, limit=30):
                response = render(
                    request,
                    "web/search.html",
                    {"error": "搜索过于频繁，请稍后再试。", "site": no_db_site},
                    status=429,
                )
                response["Retry-After"] = "60"
                return response
        except RedisError:
            response = render(
                request,
                "web/search.html",
                {"error": "搜索暂不可用，请稍后再试。", "site": no_db_site},
                status=503,
            )
            response["Retry-After"] = "60"
            return response
    page = Paginator(search_topics(query), 30).get_page(request.GET.get("page"))
    return render(request, "web/search.html", {"query": query, "page": page})


class ReportForm(forms.Form):
    category = forms.ChoiceField(label="分类", choices=Report.Category.choices)
    reason = forms.CharField(label="说明", max_length=2000, widget=forms.Textarea)


@require_safe
@never_cache
def report_queue(request):
    if not can_review(request.user):
        raise PermissionDenied()
    closed = request.GET.get("status") == "closed"
    states = [Report.Status.RESOLVED, Report.Status.REJECTED] if closed else [
        Report.Status.OPEN, Report.Status.TRIAGED,
    ]
    reports = accessible_reports(request.user).filter(status__in=states)
    page = Paginator(reports.order_by("created_at", "pk"), 30).get_page(request.GET.get("page"))
    return render(request, "web/report_queue.html", {"page": page, "closed": closed})


class ReviewForm(forms.Form):
    decision = forms.ChoiceField(label="处置", choices=[("hide", "隐藏内容"), ("reject", "驳回")])
    reason = forms.CharField(label="处置说明", max_length=1000, widget=forms.Textarea)


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
def review(request, report_id):
    if not can_review(request.user):
        raise PermissionDenied()
    report = get_object_or_404(
        accessible_reports(request.user).select_related("topic", "reply"), pk=report_id,
    )
    pending = report.status in {Report.Status.OPEN, Report.Status.TRIAGED}
    post = report.topic or report.reply
    restorable = report.status == Report.Status.RESOLVED and (
        post is not None and post.status == Topic.Status.HIDDEN
    )
    form = ReviewForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        status = 400
        if request.POST.get("decision") == "restore":
            try:
                restore_report_target(
                    actor_id=request.user.pk, report_id=report.pk,
                    reason=request.POST.get("reason", ""),
                )
            except ValidationError:
                status = 409
            else:
                return redirect("review-report", report_id=report.pk)
        elif not pending:
            status = 409
        elif form.is_valid():
            try:
                review_report(actor_id=request.user.pk, report_id=report.pk, **form.cleaned_data)
            except ReportAlreadyClosed:
                status, pending = 409, False
                report.refresh_from_db()
            except ValidationError:
                form.add_error(None, "无法执行此处置。")
            else:
                return redirect("report-queue")
    return render(
        request, "web/report_queue.html",
        {"report": report, "form": form, "pending": pending, "restorable": restorable,
         "conflict": status == 409}, status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
def report_post(request, topic_id, reply_id=None):
    if not request.user.is_authenticated:
        return redirect("login")
    topic = get_object_or_404(public_topics(), pk=topic_id)
    if reply_id is not None:
        get_object_or_404(topic.replies.filter(status=Topic.Status.PUBLISHED), pk=reply_id)
    form = ReportForm(request.POST if request.method == "POST" else None)
    status, submitted = 200, False
    if request.method == "POST":
        status = 400
        if form.is_valid():
            try:
                if _auth_budget(request, "report"):
                    submit_report(
                        reporter_id=request.user.pk, topic_id=topic.pk, reply_id=reply_id,
                        **form.cleaned_data,
                    )
                    submitted, status = True, 201
                else:
                    status = 429
            except RedisError:
                status = 503
            except ValidationError:
                form.add_error(None, "请检查举报说明。")
        if status in (429, 503):
            form.add_error(None, "暂时无法提交，请稍后再试。")
    response = render(
        request, "web/report.html", {"topic": topic, "form": form, "submitted": submitted},
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_safe
@never_cache
def member_profile(request, user_id):
    user = get_object_or_404(
        User.objects.select_related("profile", "economy_wallet"),
        pk=user_id,
        status=User.Status.ACTIVE,
    )
    recent_topics = list(
        public_topics()
        .filter(author=user)
        .select_related(None)
        .select_related("node")
        .only(
            "pk", "title", "kind", "resolution_status", "read_permission", "min_read_level",
            "is_pinned", "is_locked", "reply_count", "created_at", "node__slug", "node__name",
        )
        .order_by("-created_at", "-pk")[:15]
    )
    recent_replies = list(
        Reply.objects.filter(
            author=user,
            status=Topic.Status.PUBLISHED,
            topic__status=Topic.Status.PUBLISHED,
            topic__node__status__in=(Node.Status.ACTIVE, Node.Status.READ_ONLY),
            topic__node__group__status=Group.Status.ACTIVE,
        )
        .select_related("topic", "topic__node")
        .only(
            "pk", "floor_no", "created_at", "topic_id", "topic__title",
            "topic__node__slug", "topic__node__name",
        )
        .order_by("-created_at", "-pk")[:15]
    )
    member_wallet = getattr(user, "economy_wallet", None)
    member_roles = set(
        RoleGrant.objects.filter(user=user, revoked_at__isnull=True).values_list("role", flat=True)
    )
    member_topic_count = public_topics().filter(author=user).count()
    member_reply_count = Reply.objects.filter(author=user, status=Topic.Status.PUBLISHED).count()
    return render(
        request,
        "web/profile.html",
        {
            "member": user,
            "member_wallet": member_wallet,
            "member_progress": level_progress(member_wallet),
            "member_is_admin": user.is_superuser or ("ADMIN" in member_roles),
            "member_is_mod": "MODERATOR" in member_roles,
            "member_topic_count": member_topic_count,
            "member_reply_count": member_reply_count,
            "recent_topics": recent_topics,
            "recent_replies": recent_replies,
            "canonical_url": request.build_absolute_uri(reverse("member-profile", args=[user.pk])),
            "json_ld_data": build_profile_jsonld(
                request, user, member_topic_count, member_reply_count
            ),
        },
    )


@require_safe
@never_cache
def legacy_nodes_redirect(request):
    return redirect("node-directory", permanent=True)


@require_safe
@never_cache
def legacy_node_redirect(request, slug):
    node = public_nodes().filter(slug=slug).only("slug").first()
    target = node.slug if node is not None else public_alias_target(slug)
    if target is None:
        raise Http404()
    return redirect("node-detail", slug=target, permanent=True)


@require_safe
@never_cache
def legacy_topic_redirect(request, topic_id):
    if not public_topics().filter(pk=topic_id).exists():
        raise Http404()
    return redirect("topic-detail", topic_id=topic_id, permanent=True)


@require_safe
@never_cache
def legacy_user_redirect(request, user_id):
    if not User.objects.filter(pk=user_id, status=User.Status.ACTIVE).exists():
        raise Http404()
    return redirect("member-profile", user_id=user_id, permanent=True)


@require_safe
@never_cache
def legacy_member_redirect(request, username):
    user = User.objects.filter(username=username, status=User.Status.ACTIVE).only("pk").first()
    if user is None:
        raise Http404()
    return redirect("member-profile", user_id=user.pk, permanent=True)


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
def edit_profile(request):
    if not request.user.is_authenticated:
        return redirect("login")
    profile = Profile.objects.filter(user=request.user).first()
    initial = {"display_name": request.user.username, "timezone": "UTC"}
    if profile:
        initial = {
            "display_name": profile.display_name, "bio": profile.bio,
            "website_url": profile.website_url, "timezone": profile.timezone,
        }
    form = ProfileForm(request.POST if request.method == "POST" else None, initial=initial)
    status = 200
    if request.method == "POST":
        status = 400
        try:
            allowed = _auth_budget(request, "edit-profile", limit=15)
        except RedisError:
            allowed, status = False, 503
        if not allowed:
            status = 429 if status != 503 else 503
            form.add_error(None, "暂时无法保存资料，请稍后再试。")
        elif form.is_valid():
            try:
                save_profile(user_id=request.user.pk, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("member-profile", user_id=request.user.pk)
    response = render(
        request,
        "web/profile.html",
        {
            "form": form,
            "edit_user": User.objects.select_related("profile")
            .filter(pk=request.user.pk)
            .first(),
        },
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_safe
def node_directory(request):
    return render(
        request,
        "web/nodes.html",
        {
            "groups": public_groups(),
            "canonical_url": request.build_absolute_uri(reverse("node-directory")),
        },
    )


FEED_FILTER_TABS = (
    ("all", "全部", None),
    ("tech", "技术讨论", (Topic.Kind.DISCUSSION, Topic.Kind.GUIDE)),
    ("bench", "测评/线路", (Topic.Kind.BENCHMARK, Topic.Kind.ROUTE)),
    ("trade", "交易/拼车", (Topic.Kind.TRADE_SELL, Topic.Kind.TRADE_BUY, Topic.Kind.TRADE_GROUP)),
    ("promo", "推广", (Topic.Kind.PROMO,)),
    ("lottery", "抽奖", (Topic.Kind.LOTTERY,)),
    ("help", "求助", (Topic.Kind.HELP,)),
)
_FEED_FILTER_MAP = {key: kinds for key, _label, kinds in FEED_FILTER_TABS}
_FEED_FILTER_MAP["discuss"] = (Topic.Kind.DISCUSSION, Topic.Kind.GUIDE)

FEED_SORT_OPTIONS = (
    ("active", "最新回复", ("-is_pinned", "-last_activity_at", "-pk")),
    ("newest", "最新发布", ("-is_pinned", "-created_at", "-pk")),
    ("replies", "最多回复", ("-is_pinned", "-reply_count", "-last_activity_at", "-pk")),
)
_FEED_SORT_MAP = {key: order for key, _label, order in FEED_SORT_OPTIONS}


def _annotate_topic_feed(queryset):
    return queryset.annotate(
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


def _apply_feed_controls(queryset, query_params):
    raw_filter = query_params.get("filter", "all")
    active_filter = raw_filter if raw_filter in _FEED_FILTER_MAP else "all"
    raw_sort = query_params.get("sort", "active")
    active_sort = raw_sort if raw_sort in _FEED_SORT_MAP else "active"
    hide_done = query_params.get("hide_done") == "1"

    kinds = _FEED_FILTER_MAP[active_filter]
    if kinds is not None:
        queryset = queryset.filter(kind__in=kinds)
    if hide_done:
        queryset = queryset.exclude(
            resolution_status__in=(
                Topic.ResolutionStatus.COMPLETED,
                Topic.ResolutionStatus.SOLVED,
            )
        )
    queryset = queryset.order_by(*_FEED_SORT_MAP[active_sort])
    return queryset, {
        "filter_tabs": [(key, label) for key, label, _kinds in FEED_FILTER_TABS],
        "sort_options": [(key, label) for key, label, _order in FEED_SORT_OPTIONS],
        "active_filter": active_filter,
        "active_sort": active_sort,
        "hide_done": hide_done,
    }


@require_safe
@never_cache
def node_detail(request, slug):
    node = public_nodes().select_related("group").filter(slug=slug).first()
    if node is None:
        target = public_alias_target(slug)
        if target is None:
            raise Http404()
        return redirect("node-detail", slug=target, permanent=True)
    topics = (
        public_topics()
        .filter(node=node)
        .select_related(None)
        .select_related("author", "author__profile", "author__economy_wallet", "lottery")
        .only(
            "pk", "title", "kind", "resolution_status", "read_permission", "min_read_level",
            "is_pinned", "is_locked", "reply_count", "last_activity_at", "created_at",
            "author__username", "author__status", "author__is_superuser",
            "author__profile__avatar_asset_id", "author__profile__avatar_seed",
            "author__economy_wallet__level",
            "lottery__status", "lottery__winner_count", "lottery__prize_title",
        )
        .annotate(excerpt=Substr("body_md", 1, 180))
    )
    topics = _annotate_topic_feed(topics)
    topics, feed_ctx = _apply_feed_controls(topics, request.GET)
    page = Paginator(topics, 30).get_page(request.GET.get("page"))
    followed = request.user.is_authenticated and visible_node_follows(
        request.user.pk,
    ).filter(node=node).exists()
    return render(
        request,
        "web/node_detail.html",
        {
            "node": node,
            "page": page,
            "followed": followed,
            "canonical_url": request.build_absolute_uri(reverse("node-detail", args=[node.slug])),
            "json_ld_data": build_node_jsonld(request, node),
            **feed_ctx,
        },
    )


@require_safe
@never_cache
def followed_nodes(request):
    if not request.user.is_authenticated:
        return redirect("login")
    page = Paginator(visible_node_follows(request.user.pk), 30).get_page(request.GET.get("page"))
    return render(request, "web/followed_nodes.html", {"page": page})


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def follow_node(request, slug):
    if not request.user.is_authenticated:
        return _hx_login_required() if _is_hx(request) else redirect("login")
    action = request.POST.get("action")
    if action not in ("follow", "unfollow"):
        return HttpResponseBadRequest()
    nodes = public_nodes() if action == "follow" else Node.objects.filter(
        nodefollow__user_id=request.user.pk,
    )
    node = get_object_or_404(nodes, slug=slug)
    followed = action == "follow"
    set_node_followed(user_id=request.user.pk, node_id=node.pk, followed=followed)
    if _is_hx(request):
        return _hx_fragment(
            request, "web/partials/follow_node_button.html", {"node": node, "followed": followed},
        )
    if action == "unfollow":
        return redirect("followed-nodes")
    return redirect("node-detail", slug=slug)


class ReplyForm(forms.Form):
    body_md = forms.CharField(label="回复", max_length=30000, widget=forms.Textarea)
    reply_to_id = forms.IntegerField(
        label="引用回复编号", required=False, min_value=1, max_value=2**63 - 1,
    )


def _allowed_resolution_choices(kind):
    if kind in (Topic.Kind.TRADE_SELL, Topic.Kind.TRADE_BUY, Topic.Kind.TRADE_GROUP):
        return [
            (Topic.ResolutionStatus.OPEN, "进行中"),
            (Topic.ResolutionStatus.IN_PROGRESS, "交易中"),
            (Topic.ResolutionStatus.COMPLETED, "已成交"),
        ]
    if kind == Topic.Kind.HELP:
        return [
            (Topic.ResolutionStatus.OPEN, "进行中"),
            (Topic.ResolutionStatus.SOLVED, "已解决"),
        ]
    return []


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
def topic_detail(request, topic_id):
    topic = get_object_or_404(
        public_topics()
        .select_related(
            "node__group", "author__profile", "author__economy_wallet", "lottery", "trade_listing"
        )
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
            author_is_node_mod=Exists(
                RoleGrant.objects.filter(
                    user_id=OuterRef("author_id"),
                    revoked_at__isnull=True,
                    role="MODERATOR",
                    scope_type="NODE",
                    node_id=OuterRef("node_id"),
                )
            ),
        ),
        pk=topic_id,
    )
    can_reply = (
        request.user.is_authenticated and not topic.is_locked
        and topic.node.status == Node.Status.ACTIVE
    )
    form = ReplyForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect("login")
        if not can_reply:
            raise PermissionDenied()
        status = 400
        if form.is_valid():
            try:
                if not _auth_budget(request, "publish-reply"):
                    status = 429
                else:
                    publish_reply(
                        author_id=request.user.pk, node_id=topic.node_id,
                        topic_id=topic.pk, **form.cleaned_data,
                    )
                    return redirect("topic-detail", topic_id=topic.pk)
            except RedisError:
                status = 503
            except ValidationError:
                form.add_error(None, "请检查回复内容和引用编号。")
        if status in (429, 503):
            form.add_error(None, "暂时无法回复，请稍后再试。")
    can_view_content = can_view_topic_content(request.user, topic)
    author_only = request.GET.get("author_only") == "1"
    replies = topic.replies.filter(status=Topic.Status.PUBLISHED)
    if author_only:
        replies = replies.filter(author_id=topic.author_id)
    attachments = visible_attachments().order_by("pk")
    replies = (
        replies.select_related(
            "author", "author__profile", "author__economy_wallet", "reply_to", "reply_to__author",
        )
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
            author_is_node_mod=Exists(
                RoleGrant.objects.filter(
                    user_id=OuterRef("author_id"),
                    revoked_at__isnull=True,
                    role="MODERATOR",
                    scope_type="NODE",
                    node_id=OuterRef("topic__node_id"),
                )
            ),
        )
        .order_by("floor_no")
        .prefetch_related(
            Prefetch("attachments", queryset=attachments, to_attr="visible_images"),
        )
    )
    page = Paginator(replies, 30).get_page(request.GET.get("page"))
    reply_ids = [reply.pk for reply in page]
    topic_feed_count, reply_feed_counts = feed_counts_for_topic_page(topic.pk, reply_ids)
    can_moderate = can_moderate_node(request.user, topic.node_id)
    for reply in page:
        reply.can_edit = can_edit(reply, topic, request.user.pk)
        reply.can_view_revisions = request.user.is_authenticated and (
            reply.author_id == request.user.pk or can_moderate
        )
    can_update_resolution = (
        request.user.is_authenticated
        and not topic.is_locked
        and topic.node.status == Node.Status.ACTIVE
        and (topic.author_id == request.user.pk or can_moderate)
    )
    lottery = topic._state.fields_cache.get("lottery")
    lottery_entries = []
    lottery_winners = []
    winner_reply_ids = set()
    user_lottery_entry = None
    can_manage_lottery_flag = False
    if lottery is not None:
        lottery_entries = eligible_entries(lottery)
        lottery_winners = list(
            lottery.winners.select_related("user", "user__profile").order_by("rank")
        )
        winner_reply_ids = {w.reply_id for w in lottery_winners}
        if request.user.is_authenticated:
            user_lottery_entry = next(
                (entry for entry in lottery_entries if entry.author_id == request.user.pk),
                None,
            )
            can_manage_lottery_flag = can_manage_lottery(request.user, lottery)
    hot_reply = None
    hot_reply_feed_count = 0
    if not author_only and page.number == 1 and reply_feed_counts:
        best_reply = None
        best_count = 0
        for item in page:
            cnt = reply_feed_counts.get(item.pk, 0)
            if cnt > best_count:
                best_count = cnt
                best_reply = item
        if best_reply is not None and best_count >= 1:
            hot_reply = best_reply
            hot_reply_feed_count = best_count
    is_trade = is_trade_kind(topic.kind)
    trade_listing = topic._state.fields_cache.get("trade_listing") if is_trade else None
    seller_credit = seller_credit_summary(topic.author_id) if is_trade else None
    active_escrow = None
    can_create_escrow = False
    viewer_drumsticks = 0
    if is_trade:
        active_escrow = (
            EscrowOrder.objects.filter(
                topic_id=topic.pk,
                status__in=EscrowOrder.ACTIVE_STATUSES,
            )
            .only("id", "order_no", "status", "buyer_id", "seller_id")
            .order_by("-created_at")
            .first()
        )
        can_view_active_escrow = bool(
            active_escrow is not None
            and request.user.is_authenticated
            and (
                request.user.pk in (active_escrow.buyer_id, active_escrow.seller_id)
                or can_moderate
            )
        )
        can_create_escrow = bool(
            is_escrow_custody_enabled()
            and request.user.is_authenticated
            and not topic.is_locked
            and topic.author_id != request.user.pk
            and topic.resolution_status not in (
                Topic.ResolutionStatus.COMPLETED, Topic.ResolutionStatus.SOLVED
            )
            and active_escrow is None
        )
        if can_create_escrow:
            viewer_wallet = getattr(request.user, "economy_wallet", None)
            viewer_drumsticks = int(viewer_wallet.drumsticks) if viewer_wallet else 0
    else:
        can_view_active_escrow = False
    escrow_feedback = request.session.pop("escrow_feedback", None) if is_trade else None
    response = render(
        request, "web/topic_detail.html",
        {"topic": topic, "page": page, "can_reply": can_reply, "form": form,
         "can_view_content": can_view_content,
         "author_only": author_only,
         "topic_feed_count": topic_feed_count,
         "reply_feed_counts": reply_feed_counts,
         "hot_reply": hot_reply,
         "hot_reply_feed_count": hot_reply_feed_count,
         "lottery": lottery,
         "lottery_entry_count": len(lottery_entries),
         "lottery_winners": lottery_winners,
         "winner_reply_ids": winner_reply_ids,
         "user_lottery_entry": user_lottery_entry,
         "can_manage_lottery": can_manage_lottery_flag,
         "is_trade": is_trade,
         "trade_listing": trade_listing,
         "seller_credit": seller_credit,
         "active_escrow": active_escrow if can_view_active_escrow else None,
         "has_active_escrow": active_escrow is not None,
         "can_create_escrow": can_create_escrow,
         "escrow_custody_enabled": is_escrow_custody_enabled(),
         "viewer_drumsticks": viewer_drumsticks,
         "escrow_feedback": escrow_feedback,
         "canonical_url": request.build_absolute_uri(reverse("topic-detail", args=[topic.pk])),
         "can_edit_topic": can_edit(topic, topic, request.user.pk),
         "can_update_resolution": can_update_resolution,
         "resolution_choices": _allowed_resolution_choices(topic.kind),
         "json_ld_data": build_topic_jsonld(
             request, topic, page, reply_feed_counts, can_view_content
         ),
         "can_view_topic_revisions": request.user.is_authenticated and (
             topic.author_id == request.user.pk or can_moderate
         ),
         "can_moderate_topic": can_moderate,
         "topic_images": attachments.filter(topic=topic) if can_view_content else [],
         "followed": request.user.is_authenticated
         and TopicFollow.objects.filter(user_id=request.user.pk, topic=topic).exists(),
         "bookmarked": request.user.is_authenticated
         and visible_bookmarks(request.user.pk).filter(topic=topic).exists()}, status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_safe
@never_cache
def post_revisions(request, topic_id, reply_id=None):
    if not request.user.is_authenticated:
        return redirect("login")
    topic = get_object_or_404(Topic.objects.select_related("node__group", "author"), pk=topic_id)
    post = topic if reply_id is None else get_object_or_404(
        Reply.objects.select_related("author"), topic=topic, pk=reply_id,
    )
    is_mod = can_moderate_node(request.user, topic.node_id)
    is_public = (
        topic.status == Topic.Status.PUBLISHED
        and topic.node.status != Node.Status.HIDDEN
        and topic.node.group.status == Group.Status.ACTIVE
        and post.status == Topic.Status.PUBLISHED
    )
    if not is_mod:
        if not is_public or not can_view_topic_content(request.user, topic):
            raise Http404()
        if post.author_id != request.user.pk:
            raise PermissionDenied()
    queryset = (
        TopicRevision.objects.filter(topic=topic)
        if reply_id is None
        else ReplyRevision.objects.filter(reply=post)
    )
    revisions = queryset.select_related("editor").order_by("-version")
    page = Paginator(revisions, 30).get_page(request.GET.get("page"))
    return render(
        request, "web/revisions.html",
        {"topic": topic, "post": post, "is_reply": reply_id is not None, "page": page},
    )


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def markdown_preview(request):
    if not request.user.is_authenticated:
        return _hx_login_required() if _is_hx(request) else redirect("login")
    try:
        allowed = _request_budget("markdown-preview", [f"account:{request.user.pk}"], limit=30)
    except RedisError:
        return _hx_fragment(
            request, "web/partials/markdown_preview.html",
            {"error": "预览暂不可用，请稍后再试。"}, status=503,
        )
    if not allowed:
        response = _hx_fragment(
            request, "web/partials/markdown_preview.html",
            {"error": "预览请求过于频繁，请稍后再试。"}, status=429,
        )
        response["Retry-After"] = "60"
        return response
    body_md = request.POST.get("body_md", "")
    if len(body_md) > 30000:
        return _hx_fragment(
            request, "web/partials/markdown_preview.html",
            {"error": "内容超出最大长度限制。"}, status=400,
        )
    return _hx_fragment(request, "web/partials/markdown_preview.html", {"body_md": body_md})


@require_safe
@never_cache
def bookmarks(request):
    if not request.user.is_authenticated:
        return redirect("login")
    page = Paginator(visible_bookmarks(request.user.pk), 30).get_page(request.GET.get("page"))
    return render(request, "web/bookmarks.html", {"page": page})


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def moderate_topic(request, topic_id):
    topic = get_object_or_404(public_topics(), pk=topic_id)
    if not can_moderate_node(request.user, topic.node_id):
        raise PermissionDenied()
    try:
        control_topic(
            actor_id=request.user.pk, topic_id=topic.pk,
            action=request.POST.get("action", ""), reason=request.POST.get("reason", ""),
        )
    except ValidationError:
        return HttpResponseBadRequest("请填写处置理由并选择有效操作。")
    return redirect("topic-detail", topic_id=topic.pk)


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def update_topic_resolution_view(request, topic_id):
    if not request.user.is_authenticated:
        return _hx_login_required() if _is_hx(request) else redirect("login")
    topic = get_object_or_404(public_topics(), pk=topic_id)
    try:
        if not _auth_budget(request, "update-topic-resolution", limit=30):
            response = HttpResponse("操作过于频繁，请稍后再试。", status=429)
            response["Retry-After"] = "60"
            return response
    except RedisError:
        return HttpResponse("暂时无法更新状态，请稍后再试。", status=503)
    is_mod = can_moderate_node(request.user, topic.node_id)
    try:
        update_topic_resolution(
            actor_id=request.user.pk,
            topic_id=topic.pk,
            resolution_status=request.POST.get("resolution_status", ""),
            can_moderate=is_mod,
        )
    except ValidationError:
        return HttpResponseBadRequest("请选择有效的主题状态。")
    if _is_hx(request):
        response = HttpResponse("", status=204)
        response["HX-Redirect"] = reverse("topic-detail", args=[topic.pk])
        return response
    return redirect("topic-detail", topic_id=topic.pk)


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def bookmark_topic(request, topic_id):
    if not request.user.is_authenticated:
        return _hx_login_required() if _is_hx(request) else redirect("login")
    action = request.POST.get("action")
    if action not in ("save", "remove") or not 0 < topic_id < 2**63:
        return HttpResponseBadRequest()
    if action == "remove":
        set_bookmarked(user_id=request.user.pk, topic_id=topic_id, saved=False)
        if _is_hx(request):
            return _hx_fragment(
                request, "web/partials/bookmark_button.html",
                {
                    "topic_id": topic_id,
                    "bookmarked": False,
                    "return_to": request.POST.get("from", ""),
                },
            )
        if request.POST.get("from") == "topic" and public_topics().filter(pk=topic_id).exists():
            return redirect("topic-detail", topic_id=topic_id)
        return redirect("bookmarks")
    topic = get_object_or_404(public_topics(), pk=topic_id)
    set_bookmarked(user_id=request.user.pk, topic_id=topic.pk, saved=True)
    if _is_hx(request):
        return _hx_fragment(
            request, "web/partials/bookmark_button.html",
            {
                "topic_id": topic.pk,
                "bookmarked": True,
                "return_to": request.POST.get("from", ""),
            },
        )
    return redirect("topic-detail", topic_id=topic.pk)


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def follow_topic(request, topic_id):
    if not request.user.is_authenticated:
        return _hx_login_required() if _is_hx(request) else redirect("login")
    action = request.POST.get("action")
    if action not in ("follow", "unfollow") or not 0 < topic_id < 2**63:
        return HttpResponseBadRequest()
    if action == "follow":
        get_object_or_404(public_topics(), pk=topic_id)
    followed = action == "follow"
    set_topic_followed(user_id=request.user.pk, topic_id=topic_id, followed=followed)
    if _is_hx(request):
        return _hx_fragment(
            request, "web/partials/follow_topic_button.html",
            {"topic_id": topic_id, "followed": followed},
        )
    return redirect("topic-detail", topic_id=topic_id)


class TopicForm(forms.Form):
    title = forms.CharField(label="标题", max_length=180)
    kind = forms.ChoiceField(
        label="主题类型",
        choices=Topic.Kind.choices,
        required=False,
        initial=Topic.Kind.DISCUSSION,
    )
    resolution_status = forms.ChoiceField(
        label="状态",
        choices=Topic.ResolutionStatus.choices,
        required=False,
        initial=Topic.ResolutionStatus.OPEN,
    )
    read_permission = forms.ChoiceField(
        label="查看权限",
        choices=Topic.ReadPermission.choices,
        required=False,
        initial=Topic.ReadPermission.PUBLIC,
    )
    min_read_level = forms.TypedChoiceField(
        label="等级门槛（仅指定等级可见生效）",
        choices=[(0, "不限"), *[(i, f"Lv.{i}+") for i in range(1, 7)]],
        coerce=int,
        required=False,
        initial=0,
    )
    body_md = forms.CharField(label="正文", max_length=30000, widget=forms.Textarea)


class EditPostForm(TopicForm):
    version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = forms.CharField(label="编辑原因", max_length=300, required=False)


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
def edit_topic_post(request, topic_id, reply_id=None):
    topic = get_object_or_404(public_topics().select_related("node__group"), pk=topic_id)
    if not request.user.is_authenticated:
        return redirect("login")
    post = topic if reply_id is None else get_object_or_404(
        topic.replies.filter(status=Topic.Status.PUBLISHED), pk=reply_id,
    )
    if not can_edit(post, topic, request.user.pk):
        raise PermissionDenied()
    if request.method == "POST":
        try:
            if not _auth_budget(request, "edit-post", limit=20):
                response = HttpResponse("暂时无法编辑，请稍后再试。", status=429)
                response["Retry-After"] = "60"
                return response
        except RedisError:
            return HttpResponse("暂时无法编辑，请稍后再试。", status=503)
    if request.method == "POST" and request.POST.get("action") == "delete":
        raw_version = request.POST.get("version", "")
        if (
            request.POST.get("confirm_delete") != "yes" or not raw_version.isascii()
            or not raw_version.isdecimal() or len(raw_version) > 10
        ):
            return HttpResponseBadRequest("请确认删除。")
        try:
            delete_post(
                author_id=request.user.pk, node_id=topic.node_id, topic_id=topic.pk,
                reply_id=reply_id, version=int(raw_version),
            )
        except EditConflict:
            return HttpResponseBadRequest("内容已有更新，请重新打开编辑页。", status=409)
        if reply_id is None:
            return redirect("node-detail", slug=topic.node.slug)
        return redirect("topic-detail", topic_id=topic.pk)
    form = EditPostForm(
        request.POST if request.method == "POST" else None,
        initial={
            "body_md": post.body_md,
            "version": post.version,
            "title": topic.title,
            "kind": topic.kind,
            "resolution_status": topic.resolution_status,
            "read_permission": topic.read_permission,
            "min_read_level": topic.min_read_level,
        },
    )
    if reply_id is not None:
        del form.fields["title"]
        del form.fields["kind"]
        del form.fields["resolution_status"]
        del form.fields["read_permission"]
        del form.fields["min_read_level"]
    status = 200
    if request.method == "POST":
        status = 400
        if form.is_valid():
            try:
                edit_post(
                    author_id=request.user.pk, node_id=topic.node_id, topic_id=topic.pk,
                    reply_id=reply_id, **form.cleaned_data,
                )
            except EditConflict:
                status = 409
                form.add_error(None, "内容已有更新，请返回主题后重新打开编辑页。")
            except ValidationError as exc:
                for msg in exc.messages:
                    form.add_error(None, msg)
            else:
                return redirect("topic-detail", topic_id=topic.pk)
    return render(
        request, "web/topic_edit.html", {"topic": topic, "form": form, "post": post},
        status=status,
    )


class TopicLotteryForm(forms.Form):
    enable_lottery = forms.BooleanField(label="启用评论区抽奖", required=False)
    prize_title = forms.CharField(label="奖品名称", max_length=120, required=False)
    prize_description = forms.CharField(
        label="奖品与兑奖说明", max_length=600, required=False, widget=forms.Textarea,
    )
    winner_count = forms.IntegerField(
        label="中奖名额", min_value=1, max_value=50, initial=1, required=False,
    )
    entry_mode = forms.ChoiceField(
        label="参与方式",
        choices=Lottery.EntryMode.choices,
        initial=Lottery.EntryMode.COMMENT,
        required=False,
    )
    entry_keyword = forms.CharField(
        label="参与口令（仅口令抽奖填写）", max_length=60, required=False,
    )
    lottery_min_level = forms.TypedChoiceField(
        label="最低参与等级",
        choices=[(i, f"Lv.{i}+" if i else "不限") for i in range(7)],
        coerce=int,
        initial=0,
        required=False,
    )
    draw_hours = forms.IntegerField(
        label="自动开奖倒计时（小时）", min_value=1, max_value=720, initial=24, required=False,
    )


class TopicTradeForm(forms.Form):
    trade_mode = forms.ChoiceField(
        label="担保方式",
        choices=TradeListing.TradeMode.choices,
        initial=TradeListing.TradeMode.OPTIONAL_ESCROW,
        required=False,
    )
    price_yuan = forms.DecimalField(
        label="标价金额（选填，留空或 0 表示面议）",
        min_value=0,
        max_value=1000000,
        decimal_places=2,
        required=False,
    )
    currency = forms.ChoiceField(
        label="币种",
        choices=TradeListing.Currency.choices,
        initial=TradeListing.Currency.CNY,
        required=False,
    )
    delivery_type = forms.ChoiceField(
        label="交付方式",
        choices=TradeListing.DeliveryType.choices,
        initial=TradeListing.DeliveryType.OTHER,
        required=False,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
def new_topic(request, slug):
    node = get_object_or_404(public_nodes(), slug=slug)
    if not request.user.is_authenticated:
        return redirect("login")
    if node.status != Node.Status.ACTIVE:
        raise PermissionDenied()
    form = TopicForm(request.POST if request.method == "POST" else None)
    lottery_form = TopicLotteryForm(request.POST if request.method == "POST" else None)
    trade_form = TopicTradeForm(request.POST if request.method == "POST" else None)
    trade_privilege = user_trade_privilege_info(request.user)
    show_trade_turnstile = needs_trade_turnstile(request.user)
    status = 200
    if request.method == "POST":
        status = 400
        posted_kind = request.POST.get("kind") or Topic.Kind.DISCUSSION
        wants_lottery = posted_kind == Topic.Kind.LOTTERY or bool(
            request.POST.get("enable_lottery")
        )
        wants_trade = is_trade_kind(posted_kind)
        turnstile_ok = True
        if wants_trade and show_trade_turnstile:
            turnstile_ok, turnstile_err = verify_turnstile_token(
                request, expected_action="topic_trade"
            )
            if not turnstile_ok:
                form.add_error(None, turnstile_err)
        if (
            turnstile_ok
            and form.is_valid()
            and (not wants_lottery or lottery_form.is_valid())
            and (not wants_trade or trade_form.is_valid())
        ):
            try:
                if not _auth_budget(request, "publish-topic"):
                    status = 429
                else:
                    tdata = trade_form.cleaned_data if wants_trade else {}
                    raw_price = tdata.get("price_yuan")
                    price_cents = int((raw_price or 0) * 100) if raw_price else 0
                    with transaction.atomic():
                        topic = publish_topic(
                            node_id=node.pk,
                            author_id=request.user.pk,
                            **form.cleaned_data,
                            trade_mode=tdata.get("trade_mode") or "",
                            price_cents=price_cents,
                            currency=tdata.get("currency") or TradeListing.Currency.CNY,
                            delivery_type=(
                                tdata.get("delivery_type") or TradeListing.DeliveryType.OTHER
                            ),
                        )
                        if wants_lottery:
                            ldata = lottery_form.cleaned_data
                            hours = ldata.get("draw_hours") or 24
                            create_lottery_for_topic(
                                topic=topic,
                                host_id=request.user.pk,
                                prize_title=ldata.get("prize_title") or topic.title,
                                prize_description=ldata.get("prize_description") or "",
                                winner_count=ldata.get("winner_count") or 1,
                                entry_mode=ldata.get("entry_mode") or Lottery.EntryMode.COMMENT,
                                entry_keyword=ldata.get("entry_keyword") or "",
                                min_level=ldata.get("lottery_min_level") or 0,
                                draw_at=timezone.now() + timedelta(hours=int(hours)),
                            )
                    return redirect("topic-detail", topic_id=topic.pk)
            except RedisError:
                status = 503
            except ValidationError as exc:
                for msg in exc.messages:
                    form.add_error(None, msg)
        if status in (429, 503):
            form.add_error(None, "暂时无法发布，请稍后再试。")
    response = render(
        request,
        "web/topic_new.html",
        {
            "node": node,
            "form": form,
            "lottery_form": lottery_form,
            "trade_form": trade_form,
            "trade_privilege": trade_privilege,
            "show_trade_turnstile": show_trade_turnstile,
        },
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


class SignupForm(forms.Form):
    username = forms.CharField(label="用户名", max_length=24)
    email = forms.EmailField(label="邮箱", max_length=254)
    password = forms.CharField(
        label="密码", max_length=256, strip=False, widget=forms.PasswordInput,
    )
    invite_code = forms.CharField(label="邀请码", max_length=49, required=False)


def _safe_next_url(request) -> str:
    candidate = (request.POST.get("next") or request.GET.get("next") or "").strip()
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return ""


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
@sensitive_post_parameters("email")
def recover_account(request, resend=False):
    status, message = 200, None
    if request.method == "POST":
        email = request.POST.get("email", "")
        action_name = "resend_verification" if resend else "recover_password"
        turnstile_ok, turnstile_err = verify_turnstile_token(request, expected_action=action_name)
        if not turnstile_ok:
            status = 400
            message = turnstile_err
        else:
            try:
                if not _auth_budget(
                    request,
                    "resend-verification" if resend else "recover",
                    email=email,
                ):
                    status = 429
            except RedisError:
                status = 503
            if status == 200:
                if 0 < len(email) <= 254 and "\x00" not in email:
                    queue = queue_verification_resend if resend else queue_password_reset
                    queue(email)
                message = (
                    "如账户需要确认，请查收邮件。" if resend else "如账户可恢复，请查收重置邮件。"
                )
            else:
                message = "暂时无法提交，请稍后再试。"
    response = render(
        request, "web/recovery.html", {"message": message, "resend": resend}, status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@csrf_protect
@sensitive_post_parameters("token", "password", "confirmation")
def reset_account(request, user_id):
    message, status = None, 200
    if request.method == "POST":
        try:
            allowed = _auth_budget(request, "password-reset-submit", user_id=user_id)
        except RedisError:
            allowed, status = False, 503
        if not allowed:
            status = 503 if status == 503 else 429
            message = "暂时无法提交，请稍后再试。"
        else:
            token = request.POST.get("token", "")
            password = request.POST.get("password", "")
            confirmation = request.POST.get("confirmation", "")
            if (
                0 < len(token) <= 128 and 0 < len(password) <= 256 and len(confirmation) <= 256
                and 0 < user_id < 2**63 and reset_password(user_id, token, password, confirmation)
            ):
                return redirect("login")
            message, status = "链接无效或密码未通过校验。", 400
    response = render(
        request, "web/recovery.html", {"reset": True, "message": message}, status=status,
    )
    response["Referrer-Policy"] = "no-referrer"
    if status == 429:
        response["Retry-After"] = "60"
    return response


def _signup_budget(request):
    return _auth_budget(request, "signup", email=request.POST.get("email"))


def _auth_budget(request, action, *, limit=10, email=None, user_id=None):
    return _common_auth_budget(
        request, action, limit=limit, email=email, user_id=user_id,
    )


def _request_budget(action, subjects, *, limit):
    return _common_request_budget(action, subjects, limit=limit)


class SignInForm(forms.Form):
    email = forms.EmailField(
        label="邮箱", max_length=254, widget=forms.EmailInput(attrs={"autocomplete": "username"}),
    )
    password = forms.CharField(
        label="密码", max_length=256, strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("email", "password")
@csrf_protect
def sign_in(request):
    next_url = _safe_next_url(request)
    maint = is_maintenance_active()
    if request.user.is_authenticated:
        if maint:
            if is_active_superuser(request.user):
                if next_url.startswith("/console/") or next_url.startswith("/manage/"):
                    return redirect(next_url)
                return redirect("console:dashboard")
            return render_maintenance_response(request)
        return redirect(next_url or "home")
    status = 200
    message = (
        "站点当前处于计划维护状态，仅允许有效超级管理员登录恢复服务。" if maint else None
    )
    if request.method == "POST":
        raw_email = request.POST.get("email", "")
        turnstile_ok, turnstile_err = verify_turnstile_token(request, expected_action="login")
        if not turnstile_ok:
            status = 400
            message = turnstile_err
        else:
            try:
                allowed = _auth_budget(request, "login", email=raw_email)
            except RedisError:
                allowed, status = False, 503
            if not allowed:
                status = 429 if status == 200 else status
                message = "暂时无法登录，请稍后再试。"
            else:
                form = SignInForm(request.POST)
                user = None
                blocked_by_maintenance = False
                if form.is_valid():
                    try:
                        email = User.objects.normalize_email(form.cleaned_data["email"])
                    except ValidationError:
                        email = ""
                    candidate = (
                        User.objects.filter(email=email)
                        .only("username", "password", "is_active", "is_superuser", "status")
                        .first()
                    )
                    if maint and not (
                        candidate is not None
                        and candidate.is_active
                        and candidate.status == User.Status.ACTIVE
                        and candidate.is_superuser
                    ):
                        # Equalize password hash work without creating a member session.
                        User().set_password(form.cleaned_data["password"])
                        blocked_by_maintenance = True
                    elif candidate is not None and not candidate.has_usable_password():
                        # Equalize hash work so OAuth-only accounts cannot be timed.
                        User().set_password(form.cleaned_data["password"])
                    else:
                        user = authenticate(
                            request,
                            username=candidate.username if candidate else "",
                            password=form.cleaned_data["password"],
                        )
                if user is not None:
                    record_security_event(
                        user.pk,
                        SecurityEvent.Kind.LOGIN_SUCCEEDED,
                        address=client_address(request),
                    )
                    login(request, user)
                    if maint:
                        if next_url.startswith("/console/") or next_url.startswith("/manage/"):
                            return redirect(next_url)
                        return redirect("console:dashboard")
                    return redirect(next_url or "home")
                if blocked_by_maintenance:
                    status = 503
                    message = "站点正在计划维护中，当前仅限有效超级管理员登录执行恢复操作。"
                else:
                    status = 400
                    message = "无法登录，请检查邮箱、密码和账户状态。"
    response = render(
        request, "web/login.html",
        {
            "form": SignInForm(),
            "message": message,
            "providers": {} if maint else effective_oauth_providers(),
            "next_url": next_url,
            "maintenance_active": maint,
        },
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def sign_out(request):
    logout(request)
    return redirect("home")


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("email", "password", "invite_code")
@csrf_protect
def signup(request):
    policy = RegistrationPolicy.objects.filter(pk=1, email_signup_enabled=True).first()
    if policy is None or policy.mode == RegistrationPolicy.Mode.CLOSED:
        return render(request, "web/signup.html", {"closed": True}, status=404)
    status = 200
    message = None
    form = SignupForm()
    if request.method == "POST":
        turnstile_ok, turnstile_err = verify_turnstile_token(request, expected_action="signup")
        if not turnstile_ok:
            status = 400
            message = turnstile_err
        else:
            try:
                allowed = _signup_budget(request)
            except RedisError:
                allowed, status = False, 503
            if not allowed:
                status = status if status == 503 else 429
                message = "暂时无法提交，请稍后再试。"
            else:
                submitted = SignupForm(request.POST)
                try:
                    if not submitted.is_valid():
                        raise RegistrationError("INVALID_INPUT")
                    RegistrationService.register_email(**submitted.cleaned_data)
                except RegistrationError as exc:
                    if exc.code == "IDENTITY_CONFLICT":
                        message = "如注册成功，请查收确认邮件。"
                    else:
                        status = 400
                        message = "无法完成注册，请检查账户资料、密码和邀请码。"
                else:
                    message = "如注册成功，请查收确认邮件。"
    response = render(
        request, "web/signup.html", {"form": form, "message": message}, status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("token")
@csrf_protect
def verify_email(request):
    result = None
    status = 200
    if request.method == "POST":
        try:
            allowed = _auth_budget(request, "verify-email")
        except RedisError:
            allowed, status, result = False, 503, "unavailable"
        if not allowed:
            status = 503 if status == 503 else 429
            result = "unavailable" if status == 503 else "rate_limited"
        else:
            try:
                confirm_email_verification(request.POST.get("token"))
            except EmailVerificationError:
                result, status = "invalid", 400
            else:
                result = "confirmed"
    response = render(
        request, "web/verify_email.html", {"result": result}, status=status,
    )
    response["Referrer-Policy"] = "no-referrer"
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_safe
@never_cache
def home(request):
    topics = (
        public_topics()
        .select_related(None)
        .select_related("node", "author", "author__profile", "author__economy_wallet", "lottery")
        .only(
            "pk", "title", "kind", "resolution_status", "read_permission", "min_read_level",
            "is_pinned", "is_locked", "reply_count", "last_activity_at", "created_at",
            "node__slug", "node__name",
            "author__username", "author__status", "author__is_superuser",
            "author__profile__avatar_asset_id", "author__profile__avatar_seed",
            "author__economy_wallet__level",
            "lottery__status", "lottery__winner_count", "lottery__prize_title",
        )
        .annotate(excerpt=Substr("body_md", 1, 180))
    )
    topics = _annotate_topic_feed(topics)
    topics, feed_ctx = _apply_feed_controls(topics, request.GET)
    page = Paginator(topics, 30).get_page(request.GET.get("page"))
    site, active_announcement = load_site_and_announcement()
    sidebar_nodes = list(
        public_nodes()
        .only("slug", "name")
        .order_by("group__sort_order", "sort_order", "pk")[:24]
    )
    newest_members = list(
        User.objects.filter(status=User.Status.ACTIVE)
        .select_related("profile")
        .only(
            "pk", "username", "is_superuser",
            "profile__avatar_asset_id", "profile__avatar_seed",
        )
        .annotate(total_active=Window(expression=Count("pk")))
        .order_by("-date_joined", "-pk")[:8]
    )
    total_member_count = newest_members[0].total_active if newest_members else 0
    economy_summary = None
    user_card_stats = None
    if request.user.is_authenticated:
        economy_summary = get_daily_summary(request.user.pk)
        user_card_stats = {
            "topics": public_topics().filter(author=request.user).count(),
            "replies": Reply.objects.filter(
                author=request.user, status=Topic.Status.PUBLISHED
            ).count(),
            "bookmarks": Bookmark.objects.filter(user=request.user).count(),
            "unread_notifications": Notification.objects.filter(
                recipient=request.user, read_at__isnull=True
            ).count(),
        }
    return render(request, "web/home.html", {
        "can_review_reports": can_review(request.user),
        "page": page,
        "site": site,
        "sidebar_nodes": sidebar_nodes,
        "newest_members": newest_members,
        "total_member_count": total_member_count,
        "active_announcement": active_announcement,
        "economy_summary": economy_summary,
        "user_card_stats": user_card_stats,
        "canonical_url": request.build_absolute_uri(reverse("home")),
        "json_ld_data": build_website_jsonld(request, site),
        **feed_ctx,
    })


class LoginCodeSendForm(forms.Form):
    email = forms.EmailField(label="邮箱", max_length=254)


class LoginCodeVerifyForm(forms.Form):
    email = forms.EmailField(label="邮箱", max_length=254)
    code = forms.CharField(label="验证码", max_length=6, min_length=6)


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("email", "code")
@csrf_protect
def sign_in_code(request):
    if is_maintenance_active():
        return render_maintenance_response(request)
    next_url = _safe_next_url(request)
    if request.user.is_authenticated:
        return redirect(next_url or "home")
    status = 200
    message = None
    is_success = False
    submitted_email = ""
    if request.method == "POST":
        action = request.POST.get("action", "verify")
        submitted_email = request.POST.get("email", "").strip()
        if action == "send":
            turnstile_ok, turnstile_err = verify_turnstile_token(
                request, expected_action="login_code_send"
            )
            if not turnstile_ok:
                status = 400
                message = turnstile_err
            else:
                form = LoginCodeSendForm(request.POST)
                if form.is_valid():
                    try:
                        allowed = _auth_budget(request, "login-code-send", email=submitted_email)
                    except RedisError:
                        allowed, status = False, 503
                    if not allowed:
                        status = 429 if status == 200 else status
                        message = "请求过于频繁，请稍后再试。"
                    else:
                        request_login_code(form.cleaned_data["email"])
                        is_success = True
                        message = (
                            "如果该邮箱对应账户已激活，6 位一次性登录验证码已加入发送队列，"
                            "请在 10 分钟内查收。"
                        )
                else:
                    status = 400
                    message = "请输入有效的邮箱地址。"
        else:
            form = LoginCodeVerifyForm(request.POST)
            if form.is_valid():
                try:
                    allowed = _auth_budget(request, "login-code-verify", email=submitted_email)
                except RedisError:
                    allowed, status = False, 503
                if not allowed:
                    status = 429 if status == 200 else status
                    message = "尝试过于频繁，请稍后再试。"
                else:
                    try:
                        user = verify_login_code(
                            form.cleaned_data["email"],
                            form.cleaned_data["code"],
                            address=client_address(request),
                        )
                    except LoginCodeError as exc:
                        status = 400
                        message = str(exc)
                    else:
                        login(
                            request,
                            user,
                            backend="django.contrib.auth.backends.ModelBackend",
                        )
                        return redirect(next_url or "home")
            else:
                status = 400
                message = "请完整填写邮箱与 6 位数字验证码。"
    response = render(
        request,
        "web/login_code.html",
        {
            "message": message,
            "is_success": is_success,
            "submitted_email": submitted_email,
            "providers": effective_oauth_providers(),
            "next_url": next_url,
        },
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


@require_safe
@never_cache
def checkin_hub(request):
    summary = get_daily_summary(request.user.pk) if request.user.is_authenticated else None
    leaderboard = get_checkin_leaderboard(limit=20)
    ledger = (
        list(
            LedgerEntry.objects.filter(user_id=request.user.pk)
            .order_by("-created_at", "-pk")[:30]
        )
        if request.user.is_authenticated
        else []
    )
    policy = RegistrationPolicy.objects.filter(pk=1).first()
    can_redeem_invite = (
        request.user.is_authenticated
        and summary is not None
        and summary["progress"]["level"] >= INVITE_REDEEM_MIN_LEVEL
        and (
            (policy is not None and policy.mode == RegistrationPolicy.Mode.INVITE_ONLY)
            or request.user.is_superuser
        )
    )
    feedback = request.session.pop("checkin_feedback", None)
    issued_invite = request.session.pop("redeemed_invite_code", None)
    return render(
        request,
        "web/checkin.html",
        {
            "summary": summary,
            "leaderboard": leaderboard,
            "ledger": ledger,
            "level_table": LEVEL_TABLE,
            "invite_cost": INVITE_REDEEM_COST,
            "invite_min_level": INVITE_REDEEM_MIN_LEVEL,
            "can_redeem_invite": can_redeem_invite,
            "policy": policy,
            "feedback": feedback,
            "issued_invite": issued_invite,
        },
    )


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def claim_checkin(request):
    if not request.user.is_authenticated:
        return redirect("login")
    try:
        allowed = _auth_budget(request, "checkin-claim", limit=10)
    except RedisError:
        request.session["checkin_feedback"] = {
            "ok": False,
            "text": "签到服务暂时不可用，请稍后再试。",
        }
        return redirect("checkin-hub")
    if not allowed:
        request.session["checkin_feedback"] = {
            "ok": False,
            "text": "操作过于频繁，请稍后再试。",
        }
        return redirect("checkin-hub")
    try:
        res = perform_daily_checkin(user_id=request.user.pk)
    except EconomyError as exc:
        request.session["checkin_feedback"] = {"ok": False, "text": exc.message}
    else:
        bonus_note = (
            f"（含连续 {res['streak']} 天额外 +{res['streak_bonus']} 🍗）"
            if res["streak_bonus"]
            else ""
        )
        request.session["checkin_feedback"] = {
            "ok": True,
            "text": (
                f"签到成功！获得 {res['total_awarded']} 🍗{bonus_note}，"
                f"当前余额 {res['drumsticks']} 🍗 · Lv.{res['level']}"
            ),
        }
    return redirect("checkin-hub")


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def redeem_invite_view(request):
    if not request.user.is_authenticated:
        return redirect("login")
    try:
        allowed = _auth_budget(request, "redeem-invite", limit=5)
    except RedisError:
        request.session["checkin_feedback"] = {
            "ok": False,
            "text": "兑换服务暂时不可用，请稍后再试。",
        }
        return redirect("checkin-hub")
    if not allowed:
        request.session["checkin_feedback"] = {
            "ok": False,
            "text": "兑换过于频繁，请稍后再试。",
        }
        return redirect("checkin-hub")
    try:
        code = redeem_invitation_with_drumsticks(user_id=request.user.pk)
    except EconomyError as exc:
        request.session["checkin_feedback"] = {"ok": False, "text": exc.message}
    else:
        request.session["redeemed_invite_code"] = code
        request.session["checkin_feedback"] = {
            "ok": True,
            "text": (
                f"已消耗 {INVITE_REDEEM_COST} 鸡腿成功兑换单次邀请码，"
                "请妥善保管（仅展示一次）。"
            ),
        }
    return redirect("checkin-hub")


@require_http_methods(["POST"])
@never_cache
@csrf_protect
def feed_post(request, target_kind, target_id):
    if not request.user.is_authenticated:
        return redirect("login")
    kind_upper = str(target_kind).upper()
    if kind_upper == FreeFeed.TargetKind.TOPIC:
        topic = get_object_or_404(public_topics(), pk=target_id)
        if not can_view_topic_content(request.user, topic):
            raise Http404()
        recipient_id = topic.author_id
        redirect_url = reverse("topic-detail", args=[topic.pk])
    elif kind_upper == FreeFeed.TargetKind.REPLY:
        reply = get_object_or_404(
            Reply.objects.select_related("topic", "topic__node__group"),
            pk=target_id,
            status=Topic.Status.PUBLISHED,
        )
        topic = reply.topic
        if (
            topic.status != Topic.Status.PUBLISHED
            or topic.node.status == Node.Status.HIDDEN
            or topic.node.group.status != Group.Status.ACTIVE
            or not can_view_topic_content(request.user, topic)
        ):
            raise Http404()
        recipient_id = reply.author_id
        redirect_url = f"{reverse('topic-detail', args=[topic.pk])}#reply-{reply.pk}"
    else:
        return HttpResponseBadRequest("Invalid target kind.")

    try:
        allowed = _auth_budget(request, "economy-feed", limit=30)
    except RedisError:
        return HttpResponse("暂时无法投喂，请稍后再试。", status=503)
    if not allowed:
        resp = HttpResponse("投喂过于频繁，请稍后再试。", status=429)
        resp["Retry-After"] = "60"
        return resp
    try:
        give_free_feed(
            giver_id=request.user.pk,
            recipient_id=recipient_id,
            target_kind=kind_upper,
            target_id=target_id,
        )
    except EconomyError as exc:
        if _is_hx(request):
            return HttpResponse(exc.message, status=400)
        return redirect(redirect_url)
    return redirect(redirect_url)


@require_safe
@never_cache
def robots(request):
    body = "User-agent: *\nDisallow: /\n"
    if indexing_enabled():
        body += "".join(
            f"Allow: {path}\n"
            for path in (
                "/$", "/nodes$", "/go/", "/t/", "/u/",
                "/featured/", "/about/", "/feed.xml", "/llms.txt", "/llms-full.txt",
            )
        )
        for action in (
            "new", "edit", "revisions", "report", "moderate", "resolution",
            "bookmark", "follow", "attachments",
        ):
            body += f"Disallow: /*/{action}/\n"
        for param in ("sort", "hide_done", "author_only"):
            body += f"Disallow: /*?{param}=\n"
        body += "Disallow: /search/\nAllow: /sitemap.xml\nAllow: /sitemap-\n"
        body += f"Sitemap: {request.build_absolute_uri(reverse('sitemap-index'))}\n"
    return HttpResponse(body, content_type="text/plain; charset=utf-8")


@require_safe
def live(request):
    response = JsonResponse({'status': 'ok'})
    response['Cache-Control'] = 'no-store'
    return response


@require_safe
def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
        migrations = executor.MigrationExecutor(connection)
        if migrations.migration_plan(migrations.loader.graph.leaf_nodes()):
            response = JsonResponse({'status': 'unavailable'}, status=503)
            response['Cache-Control'] = 'no-store'
            return response
        with Redis.from_url(settings.REDIS_URL, socket_timeout=2,
                            socket_connect_timeout=2,
                            password=settings.REDIS_PASSWORD) as client:
            client.ping()
    except Exception:
        response = JsonResponse({'status': 'unavailable'}, status=503)
    else:
        response = JsonResponse({'status': 'ok'})
    response['Cache-Control'] = 'no-store'
    return response
