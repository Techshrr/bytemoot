"""Core views for /console/: dashboard, reauth, settings, security, oauth, email, audit, system."""

from __future__ import annotations

import os
import sys
import uuid
from datetime import timedelta

import django
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.paginator import Paginator
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from apps.accounts.models import SecurityEvent, User
from apps.discussions.models import Reply, Topic
from apps.economy.models import Wallet
from apps.escrow.models import EscrowOrder
from apps.invitations.errors import InvitationError
from apps.invitations.models import Invitation
from apps.invitations.services import issue as issue_invite
from apps.invitations.services import revoke as revoke_invite
from apps.moderation.models import Report
from apps.notifications.models import Notification, OutboxEvent
from apps.siteconfig.models import (
    ChangeLog,
    IntegrationConfig,
    RegistrationPolicy,
    SiteSettings,
)
from apps.siteconfig.runtime import (
    effective_smtp_config,
    effective_turnstile_config,
    oauth_provider_status,
)
from apps.siteconfig.secrets import inspect_all_secrets
from apps.siteconfig.services import (
    PolicyConflict,
    rollback_site_settings,
    update_integration_config,
    update_registration_policy,
    update_site_settings,
)
from apps.web.client_address import client_address

from .diagnostics import run_oauth_diagnostic, run_smtp_diagnostic, run_turnstile_diagnostic
from .security import (
    console_budget,
    console_context,
    console_required,
    mark_reauth,
    rate_limit_response,
    verify_sensitive_post,
)

EMAIL_TEMPLATE_SPECS = (
    ("verify_email", "邮箱注册确认邮件", {"heading": "确认你的邮箱", "link": "https://example.test/#v"}),
    ("password_reset", "找回密码重置邮件", {"heading": "密码重置请求", "link": "https://example.test/#r"}),
    ("login_code", "6 位登录验证码邮件", {"heading": "一次性登录验证码", "code": "123456"}),
    (
        "provider_notice",
        "第三方登录绑定/解绑提醒",
        {"heading": "已绑定 GitHub 登录方式", "action_mode": "linked", "provider_label": "GitHub"},
    ),
    (
        "moderation_hidden",
        "内容审核隐藏通知",
        {"heading": "社区内容状态变更通知", "kind_label": "主题"},
    ),
    (
        "escrow_status",
        "担保交易状态变迁通知",
        {
            "heading": "担保单进度更新",
            "order_no": "BM-ESC-DEMO",
            "topic_title": "示例交易主题",
            "status_label": "资金已托管",
            "amount_display": "¥280.00",
            "detail_url": "https://example.test/escrow/orders/1/",
            "note": "示例预览文本",
        },
    ),
)


@require_safe
@never_cache
@console_required()
def dashboard(request):
    today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    kpis = {
        "total_users": User.objects.count(),
        "active_users": User.objects.filter(status=User.Status.ACTIVE, is_active=True).count(),
        "suspended_users": User.objects.filter(status=User.Status.SUSPENDED).count(),
        "new_users_today": User.objects.filter(date_joined__gte=today_start).count(),
        "published_topics": Topic.objects.filter(status=Topic.Status.PUBLISHED).count(),
        "total_replies": Reply.objects.filter(status=Topic.Status.PUBLISHED).count(),
        "open_reports": Report.objects.filter(
            status__in=[Report.Status.OPEN, Report.Status.TRIAGED]
        ).count(),
        "active_escrows": EscrowOrder.objects.filter(
            status__in=EscrowOrder.ACTIVE_STATUSES
        ).count(),
        "disputed_escrows": EscrowOrder.objects.filter(
            status=EscrowOrder.Status.DISPUTED
        ).count(),
        "pending_outbox": OutboxEvent.objects.filter(status=OutboxEvent.Status.PENDING).count(),
        "failed_outbox": OutboxEvent.objects.filter(status=OutboxEvent.Status.FAILED).count(),
        "total_checkins": Wallet.objects.filter(total_checkins__gt=0).count(),
    }
    pending_reports = list(
        Report.objects.select_related("reporter", "topic", "reply")
        .filter(status__in=[Report.Status.OPEN, Report.Status.TRIAGED])
        .order_by("created_at")[:6]
    )
    disputed_orders = list(
        EscrowOrder.objects.select_related("topic", "seller", "buyer")
        .filter(status__in=[EscrowOrder.Status.DISPUTED, EscrowOrder.Status.AWAITING_DEPOSIT])
        .order_by("-updated_at")[:6]
    )
    recent_logs = list(
        ChangeLog.objects.select_related("actor").order_by("-created_at", "-pk")[:8]
    )
    integrations = {
        "turnstile": effective_turnstile_config(),
        "google": oauth_provider_status("google"),
        "github": oauth_provider_status("github"),
        "smtp": effective_smtp_config(),
        "storage_backend": getattr(settings, "MEDIA_STORAGE_BACKEND", ""),
        "storage_is_r2": (getattr(settings, "MEDIA_STORAGE_BACKEND", "") or "").endswith(
            "PrivateR2Storage"
        ),
        "r2_bucket": getattr(settings, "R2_BUCKET", ""),
    }
    return render(
        request,
        "console/dashboard.html",
        console_context(
            request,
            nav="dashboard",
            kpis=kpis,
            pending_reports=pending_reports,
            disputed_orders=disputed_orders,
            recent_logs=recent_logs,
            integrations=integrations,
        ),
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("password")
@csrf_protect
@console_required()
def reauth(request):
    next_url = (request.GET.get("next") or request.POST.get("next") or "").strip()
    if not next_url.startswith("/console/"):
        next_url = reverse("console:dashboard")
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "reauth", limit=15)
        if not allowed:
            return rate_limit_response() if code == 429 else render(
                request, "console/reauth.html", status=503
            )
        pwd = request.POST.get("password") or ""
        if 0 < len(pwd) <= 256 and request.user.check_password(pwd):
            mark_reauth(request)
            ChangeLog.objects.create(
                actor=request.user,
                subject="console_reauth",
                old_values={},
                new_values={"ok": True},
                reason="管理员完成 Console 近期身份重认证",
            )
            return redirect(next_url)
        status = 403
        feedback = {"ok": False, "message": "当前管理员密码校验失败。"}
        ChangeLog.objects.create(
            actor=request.user,
            subject="console_reauth_failed",
            old_values={},
            new_values={"ok": False, "ip_hint": client_address(request)[:64]},
            reason="管理员 Console 近期身份重认证密码校验失败",
        )
    events = list(
        SecurityEvent.objects.filter(user=request.user, expires_at__gt=timezone.now())
        .order_by("-created_at", "-pk")[:15]
    )
    reauth_logs = list(
        ChangeLog.objects.filter(
            actor=request.user,
            subject__in=["console_reauth", "console_reauth_failed"],
        ).order_by("-created_at", "-pk")[:10]
    )
    return render(
        request,
        "console/reauth.html",
        console_context(
            request,
            nav="reauth",
            feedback=feedback,
            next_url=next_url,
            events=events,
            reauth_logs=reauth_logs,
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def settings_view(request):
    site_obj, _ = SiteSettings.objects.get_or_create(pk=1)
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "settings", limit=20)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        else:
            action = request.POST.get("action") or "save"
            try:
                expected_ver = int(request.POST.get("version") or site_obj.version)
            except (TypeError, ValueError):
                expected_ver = site_obj.version
            reason = request.POST.get("reason") or ""
            try:
                if action == "rollback":
                    log_id = int(request.POST.get("changelog_id") or 0)
                    site_obj = rollback_site_settings(
                        actor=request.user,
                        changelog_id=log_id,
                        reason=reason or "管理员执行配置回滚",
                        expected_version=expected_ver,
                    )
                    feedback = {
                        "ok": True,
                        "message": f"已还原历史站点设置（当前第 {site_obj.version} 版）。",
                    }
                else:
                    site_obj = update_site_settings(
                        actor=request.user,
                        reason=reason,
                        expected_version=expected_ver,
                        site_name=request.POST.get("site_name") or "",
                        site_description=request.POST.get("site_description") or "",
                        site_keywords=request.POST.get("site_keywords") or "",
                        footer_notice=request.POST.get("footer_notice") or "",
                        legal_version=request.POST.get("legal_version") or "v1.0-draft",
                        default_locale=request.POST.get("default_locale") or "zh-hans",
                        maintenance_mode=request.POST.get("maintenance_mode") == "on",
                        robots_indexing_enabled=(
                            request.POST.get("robots_indexing_enabled") == "on"
                        ),
                    )
                    feedback = {
                        "ok": True,
                        "message": f"全站与搜索引擎设置已保存（当前第 {site_obj.version} 版）。",
                    }
            except PolicyConflict:
                status = 409
                feedback = {"ok": False, "message": "页面配置已被其他操作更新，请刷新页面后重试。"}
            except (ValidationError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    site_obj.refresh_from_db()
    history = list(
        ChangeLog.objects.select_related("actor")
        .filter(subject="site_settings")
        .order_by("-created_at", "-pk")[:12]
    )
    return render(
        request,
        "console/settings.html",
        console_context(
            request,
            nav="settings",
            feedback=feedback,
            site_obj=site_obj,
            history=history,
            deploy_robots_allowed=bool(getattr(settings, "ALLOW_ROBOTS_INDEXING", False)),
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def security_view(request):
    policy = RegistrationPolicy.objects.get(pk=1)
    integ, _ = IntegrationConfig.objects.get_or_create(pk=1)
    feedback = None
    issued_code = None
    diag_result = None
    status = 200

    if request.method == "POST":
        allowed, code = console_budget(request, "security", limit=25)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        action = request.POST.get("action") or ""
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        elif action == "test_turnstile":
            diag_result = run_turnstile_diagnostic(actor=request.user)
            feedback = {
                "ok": diag_result["ok"],
                "message": diag_result["summary"],
                "level": diag_result["level"],
                "level_label": diag_result["level_label"],
                "limitation": diag_result.get("limitation", ""),
            }
        else:
            try:
                if action == "policy":
                    policy = update_registration_policy(
                        actor=request.user,
                        mode=request.POST.get("mode") or policy.mode,
                        email_signup_enabled=(
                            request.POST.get("email_signup_enabled") == "on"
                        ),
                        google_signup_enabled=(
                            request.POST.get("google_signup_enabled") == "on"
                        ),
                        github_signup_enabled=(
                            request.POST.get("github_signup_enabled") == "on"
                        ),
                        reason=request.POST.get("reason") or "",
                        expected_version=int(request.POST.get("version") or policy.version),
                    )
                    _reg_labels = {
                        "CLOSED": "关闭注册",
                        "INVITE_ONLY": "仅允许邀请码注册",
                        "OPEN": "开放注册",
                    }
                    feedback = {
                        "ok": True,
                        "message": (
                            f"注册方式已更新为：{_reg_labels.get(policy.mode, policy.mode)}。"
                        ),
                    }
                elif action == "turnstile":
                    integ = update_integration_config(
                        actor=request.user,
                        reason=request.POST.get("reason") or "",
                        expected_version=int(request.POST.get("version") or integ.version),
                        turnstile_enabled=request.POST.get("turnstile_enabled") == "on",
                        turnstile_site_key=request.POST.get("turnstile_site_key") or "",
                        turnstile_hostnames=request.POST.get("turnstile_hostnames") or "",
                        turnstile_gate_auth=(
                            request.POST.get("turnstile_gate_auth") == "on"
                        ),
                        turnstile_gate_low_level_trade=(
                            request.POST.get("turnstile_gate_low_level_trade") == "on"
                        ),
                    )
                    feedback = {"ok": True, "message": "Cloudflare 人机验证设置已保存并生效。"}
                elif action == "issue_invite":
                    max_uses = int(request.POST.get("max_uses") or 1)
                    days = int(request.POST.get("expire_days") or 0)
                    expires_at = timezone.now() + timedelta(days=days) if days > 0 else None
                    bound_email = (request.POST.get("bound_email") or "").strip() or None
                    note = (request.POST.get("note") or "").strip()
                    issued_code = issue_invite(
                        actor=request.user,
                        max_uses=max_uses,
                        expires_at=expires_at,
                        bound_email=bound_email,
                        note=note,
                    )
                    status = 201
                    feedback = {"ok": True, "message": "新邀请码已签发，请立即复制保存。"}
                elif action == "revoke_invite":
                    inv_id = int(request.POST.get("invitation_id") or 0)
                    revoke_invite(
                        actor=request.user,
                        invitation_id=inv_id,
                        reason=request.POST.get("reason") or "管理员在控制台撤销邀请码",
                    )
                    feedback = {"ok": True, "message": f"邀请码 #{inv_id} 已撤销。"}
                else:
                    status = 400
                    feedback = {"ok": False, "message": "未知的安全设置操作。"}
            except PolicyConflict:
                status = 409
                feedback = {"ok": False, "message": "页面配置已被其他操作更新，请刷新页面后重试。"}
            except (ValidationError, InvitationError, ImproperlyConfigured, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    policy.refresh_from_db()
    integ.refresh_from_db()
    state_filter = (request.GET.get("inv_state") or "").strip()
    inv_qs = Invitation.objects.select_related("issuer").order_by("-created_at", "-pk")
    if state_filter in Invitation.State.values:
        inv_qs = inv_qs.filter(state=state_filter)
    invites_page = Paginator(inv_qs, 20).get_page(request.GET.get("page"))

    resp = render(
        request,
        "console/security.html",
        console_context(
            request,
            nav="security",
            feedback=feedback,
            policy=policy,
            integ=integ,
            ts_runtime=effective_turnstile_config(),
            secrets_bundle=inspect_all_secrets(),
            invites_page=invites_page,
            state_filter=state_filter,
            issued_code=issued_code,
            diag_result=diag_result,
        ),
        status=status,
    )
    return resp


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def oauth_view(request):
    from allauth.socialaccount.models import SocialAccount

    integ, _ = IntegrationConfig.objects.get_or_create(pk=1)
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "oauth", limit=20)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        action = request.POST.get("action") or "save"
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        elif action in {"test_google", "test_github"}:
            prov = "google" if action == "test_google" else "github"
            res = run_oauth_diagnostic(actor=request.user, provider=prov, request=request)
            feedback = {
                "ok": res["ok"],
                "message": res["summary"],
                "level": res["level"],
                "level_label": res["level_label"],
                "limitation": res.get("limitation", ""),
            }
        else:
            try:
                integ = update_integration_config(
                    actor=request.user,
                    reason=request.POST.get("reason") or "",
                    expected_version=int(request.POST.get("version") or integ.version),
                    google_oauth_enabled=request.POST.get("google_oauth_enabled") == "on",
                    google_client_id=request.POST.get("google_client_id") or "",
                    github_oauth_enabled=request.POST.get("github_oauth_enabled") == "on",
                    github_client_id=request.POST.get("github_client_id") or "",
                )
                feedback = {"ok": True, "message": "第三方登录设置已保存。"}
            except PolicyConflict:
                status = 409
                feedback = {"ok": False, "message": "页面配置已被其他操作更新，请刷新页面后重试。"}
            except (ValidationError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    integ.refresh_from_db()
    google_st = oauth_provider_status("google")
    github_st = oauth_provider_status("github")
    google_st["callback_url"] = request.build_absolute_uri(reverse("google_callback"))
    github_st["callback_url"] = request.build_absolute_uri(reverse("github_callback"))
    linked_stats = {
        "google": SocialAccount.objects.filter(provider="google").count(),
        "github": SocialAccount.objects.filter(provider="github").count(),
    }
    invariants = {
        "auto_signup_off": not bool(getattr(settings, "SOCIALACCOUNT_AUTO_SIGNUP", True)),
        "email_auto_connect_off": not bool(
            getattr(settings, "SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT", True)
        ),
        "store_tokens_off": not bool(getattr(settings, "SOCIALACCOUNT_STORE_TOKENS", True)),
    }
    return render(
        request,
        "console/oauth.html",
        console_context(
            request,
            nav="oauth",
            feedback=feedback,
            integ=integ,
            google_st=google_st,
            github_st=github_st,
            linked_stats=linked_stats,
            invariants=invariants,
        ),
        status=status,
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def email_view(request):
    integ, _ = IntegrationConfig.objects.get_or_create(pk=1)
    feedback = None
    status = 200
    preview_key = (request.GET.get("preview") or "verify_email").strip()

    if request.method == "POST":
        allowed, code = console_budget(request, "email", limit=20)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        action = request.POST.get("action") or "save"
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        elif action == "test_smtp":
            res = run_smtp_diagnostic(actor=request.user)
            feedback = {
                "ok": res["ok"],
                "message": res["summary"],
                "level": res["level"],
                "level_label": res["level_label"],
                "limitation": res.get("limitation", ""),
            }
        elif action == "retry_outbox":
            ev_id = request.POST.get("event_id")
            qs = OutboxEvent.objects.filter(status=OutboxEvent.Status.FAILED)
            try:
                if ev_id:
                    qs = qs.filter(pk=int(ev_id))
            except (TypeError, ValueError):
                status = 400
                feedback = {"ok": False, "message": "无效的邮件任务编号。"}
            else:
                updated = qs.update(
                    status=OutboxEvent.Status.PENDING,
                    attempts=0,
                    next_attempt_at=timezone.now(),
                    locked_by=None,
                    lease_expires_at=None,
                )
                ChangeLog.objects.create(
                    actor=request.user,
                    subject="outbox_retry",
                    old_values={},
                    new_values={"requeued_count": updated, "event_id": ev_id or "ALL_FAILED"},
                    reason="管理员重新发送失败的邮件任务",
                )
                feedback = {
                    "ok": True,
                    "message": f"已将 {updated} 项失败邮件任务重新加入发送队列。",
                }
        else:
            try:
                port = int(request.POST.get("smtp_port") or 587)
                integ = update_integration_config(
                    actor=request.user,
                    reason=request.POST.get("reason") or "",
                    expected_version=int(request.POST.get("version") or integ.version),
                    smtp_enabled=request.POST.get("smtp_enabled") == "on",
                    smtp_host=request.POST.get("smtp_host") or "",
                    smtp_port=port,
                    smtp_user=request.POST.get("smtp_user") or "",
                    smtp_use_tls=request.POST.get("smtp_use_tls") == "on",
                    smtp_use_ssl=request.POST.get("smtp_use_ssl") == "on",
                    smtp_from_email=request.POST.get("smtp_from_email") or "",
                )
                feedback = {"ok": True, "message": "邮件服务器设置已保存。"}
            except PolicyConflict:
                status = 409
                feedback = {"ok": False, "message": "页面配置已被其他操作更新，请刷新页面后重试。"}
            except (ValidationError, ValueError) as exc:
                status = 400
                feedback = {"ok": False, "message": str(exc)}

    integ.refresh_from_db()
    smtp_cfg = effective_smtp_config()
    outbox_status = (request.GET.get("outbox_status") or "").strip()
    outbox_stats = {
        "pending": OutboxEvent.objects.filter(status=OutboxEvent.Status.PENDING).count(),
        "processing": OutboxEvent.objects.filter(status=OutboxEvent.Status.PROCESSING).count(),
        "done": OutboxEvent.objects.filter(status=OutboxEvent.Status.DONE).count(),
        "failed": OutboxEvent.objects.filter(status=OutboxEvent.Status.FAILED).count(),
    }
    outbox_qs = OutboxEvent.objects.order_by("-created_at", "-pk")
    if outbox_status in OutboxEvent.Status.values:
        outbox_qs = outbox_qs.filter(status=outbox_status)
    outbox_page = Paginator(outbox_qs, 25).get_page(request.GET.get("page"))
    notif_stats = {
        "total": Notification.objects.count(),
        "unread": Notification.objects.filter(read_at__isnull=True).count(),
    }

    preview_spec = next(
        (s for s in EMAIL_TEMPLATE_SPECS if s[0] == preview_key),
        EMAIL_TEMPLATE_SPECS[0],
    )
    cur_site = (
        SiteSettings.objects.filter(pk=1).values_list("site_name", flat=True).first()
        or "ByteMoot"
    )
    preview_txt = render_to_string(
        f"emails/{preview_spec[0]}.txt",
        {"site_name": cur_site, "subject": preview_spec[1], **preview_spec[2]},
    )

    return render(
        request,
        "console/email.html",
        console_context(
            request,
            nav="email",
            feedback=feedback,
            integ=integ,
            smtp_cfg=smtp_cfg,
            outbox_stats=outbox_stats,
            outbox_events=outbox_page,
            outbox_page=outbox_page,
            outbox_status=outbox_status,
            outbox_statuses=OutboxEvent.Status.choices,
            notif_stats=notif_stats,
            templates=EMAIL_TEMPLATE_SPECS,
            preview_key=preview_spec[0],
            preview_label=preview_spec[1],
            preview_txt=preview_txt,
        ),
        status=status,
    )


@require_safe
@never_cache
@console_required()
def audit_view(request):
    subject = (request.GET.get("subject") or "").strip()
    q = (request.GET.get("q") or "").strip()
    qs = ChangeLog.objects.select_related("actor").order_by("-created_at", "-pk")
    if subject:
        qs = qs.filter(subject=subject)
    if q:
        qs = qs.filter(
            Q(reason__icontains=q) | Q(subject__icontains=q) | Q(actor__username__icontains=q)
        )
    subjects = list(
        ChangeLog.objects.values_list("subject", flat=True).distinct().order_by("subject")
    )
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    return render(
        request,
        "console/audit.html",
        console_context(
            request, nav="audit", page=page, subjects=subjects, subject_filter=subject, q=q
        ),
    )


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("current_password")
@csrf_protect
@console_required()
def system_view(request):
    feedback = None
    status = 200
    if request.method == "POST":
        allowed, code = console_budget(request, "system", limit=15)
        if not allowed:
            return rate_limit_response() if code == 429 else HttpResponse(status=503)
        ok_auth, err_auth = verify_sensitive_post(request)
        if not ok_auth:
            status = 403
            feedback = {"ok": False, "message": err_auth}
        elif request.POST.get("action") == "retry_failed_outbox":
            count = OutboxEvent.objects.filter(status=OutboxEvent.Status.FAILED).update(
                status=OutboxEvent.Status.PENDING,
                attempts=0,
                next_attempt_at=timezone.now(),
                locked_by=None,
                lease_expires_at=None,
            )
            ChangeLog.objects.create(
                actor=request.user,
                subject="system_outbox_retry",
                old_values={},
                new_values={"requeued": count},
                reason="系统状态页面重新触发失败邮件队列任务",
            )
            feedback = {"ok": True, "message": f"已将 {count} 项失败邮件任务重新加入发送队列。"}

    db_ok = True
    pg_version = "PostgreSQL"
    migration_count = 0
    db_role_info = {
        "session_user": "-",
        "is_superuser": False,
        "table_owner": "-",
        "is_hardened": False,
    }
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT version()")
            row = cur.fetchone()
            if row and row[0]:
                pg_version = " ".join(str(row[0]).split()[:2])
            cur.execute(
                """
                SELECT
                    session_user,
                    COALESCE((
                        SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = session_user
                    ), false),
                    COALESCE((
                        SELECT tableowner FROM pg_catalog.pg_tables
                        WHERE schemaname = 'public' AND tablename = 'siteconfig_change_log'
                    ), '')
                """
            )
            role_row = cur.fetchone()
            if role_row:
                s_user, is_su, t_owner = role_row
                db_role_info = {
                    "session_user": s_user,
                    "is_superuser": bool(is_su),
                    "table_owner": t_owner or "-",
                    "is_hardened": bool(not is_su and t_owner and t_owner != s_user),
                }
        migration_count = MigrationRecorder.Migration.objects.count()
    except Exception:
        db_ok = False

    redis_ok = True
    try:
        probe_key = f"bytemoot:health:{uuid.uuid4().hex}"
        cache.set(probe_key, "1", 5)
        redis_ok = cache.get(probe_key) == "1"
        cache.delete(probe_key)
    except Exception:
        redis_ok = False

    secrets_bundle = inspect_all_secrets()
    outbox_failed = OutboxEvent.objects.filter(status=OutboxEvent.Status.FAILED).count()
    outbox_pending = OutboxEvent.objects.filter(status=OutboxEvent.Status.PENDING).count()
    app_version = (
        os.environ.get("BYTEMOOT_APP_VERSION")
        or os.environ.get("BYTEMOOT_IMAGE")
        or "v1.0.1-rc4"
    ).strip()
    backup_endpoint_ready = bool((os.environ.get("BACKUP_S3_ENDPOINT_URL") or "").strip())
    pitr_enabled = (os.environ.get("BYTEMOOT_PITR_ENABLED") or "").strip() == "1"
    return render(
        request,
        "console/system.html",
        console_context(
            request,
            nav="system",
            feedback=feedback,
            health={
                "db_ok": db_ok,
                "pg_version": pg_version,
                "migration_count": migration_count,
                "redis_ok": redis_ok,
                "python_version": sys.version.split()[0],
                "django_version": django.get_version(),
                "app_version": app_version,
                "storage_backend": getattr(settings, "MEDIA_STORAGE_BACKEND", ""),
                "search_provider": getattr(settings, "SEARCH_PROVIDER", ""),
                "debug_mode": bool(getattr(settings, "DEBUG", False)),
                "outbox_pending": outbox_pending,
                "outbox_failed": outbox_failed,
                "backup_endpoint_ready": backup_endpoint_ready,
                "pitr_enabled": pitr_enabled,
                "escrow_custody_enabled": bool(
                    getattr(settings, "ESCROW_CUSTODY_ENABLED", False)
                ),
                "db_role_info": db_role_info,
            },
            secrets_bundle=secrets_bundle,
        ),
        status=status,
    )
