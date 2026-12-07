"""Server-side authorization, recent re-authentication, rate limiting, and audit helpers."""

from __future__ import annotations

import time
from functools import wraps
from urllib.parse import quote

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from redis.exceptions import RedisError

from apps.accounts.models import User
from apps.escrow.models import EscrowOrder
from apps.moderation.models import Report
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog
from common.rate_limit import auth_budget

REAUTH_TTL_SECONDS = 900
REAUTH_TS_KEY = "_console_reauth_ts"
REAUTH_UID_KEY = "_console_reauth_uid"
REAUTH_HASH_KEY = "_console_reauth_hash"


def _active_superuser(user) -> bool:
    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_active", False)
        and getattr(user, "status", "") == User.Status.ACTIVE
        and getattr(user, "is_superuser", False)
    )


def _session_hash_prefix(user) -> str:
    return (user.get_session_auth_hash() or "")[:16]


def is_reauth_valid(request) -> bool:
    if not _active_superuser(getattr(request, "user", None)):
        return False
    sess = request.session
    ts = sess.get(REAUTH_TS_KEY)
    uid = sess.get(REAUTH_UID_KEY)
    hsh = sess.get(REAUTH_HASH_KEY)
    if (
        not isinstance(ts, int)
        or uid != request.user.pk
        or hsh != _session_hash_prefix(request.user)
    ):
        return False
    return time.time() - ts <= REAUTH_TTL_SECONDS


def mark_reauth(request) -> None:
    request.session[REAUTH_TS_KEY] = int(time.time())
    request.session[REAUTH_UID_KEY] = request.user.pk
    request.session[REAUTH_HASH_KEY] = _session_hash_prefix(request.user)


def clear_reauth(request) -> None:
    for key in (REAUTH_TS_KEY, REAUTH_UID_KEY, REAUTH_HASH_KEY):
        request.session.pop(key, None)


def verify_sensitive_post(request) -> tuple[bool, str]:
    """Verify either active 15-min reauth window or current_password submitted with the POST."""
    if not _active_superuser(getattr(request, "user", None)):
        return False, "权限不足。"
    if is_reauth_valid(request):
        return True, ""
    pwd = request.POST.get("current_password") or ""
    if 0 < len(pwd) <= 256 and request.user.check_password(pwd):
        mark_reauth(request)
        return True, ""
    return False, "近期重认证已过期，请先输入当前管理员密码完成身份核验。"


def console_budget(request, action: str, *, limit: int = 25) -> tuple[bool, int]:
    try:
        allowed = auth_budget(request, f"console-{action}", limit=limit)
    except RedisError:
        return False, 503
    if not allowed:
        return False, 429
    return True, 200


def console_required(*, require_reauth: bool = False):
    """Enforce active superuser on all /console/* views; log unauthorized authenticated access."""

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            user = getattr(request, "user", None)
            if user is None or not getattr(user, "is_authenticated", False):
                target = f"{reverse('login')}?next={quote(request.get_full_path())}"
                return redirect(target)
            if not _active_superuser(user):
                ChangeLog.objects.create(
                    actor=user,
                    subject="console_access_denied",
                    old_values={},
                    new_values={"path": request.path[:160], "method": request.method},
                    reason="Non-superuser attempted to access super admin console",
                )
                raise PermissionDenied("需要有效超级管理员权限。")
            if require_reauth and not is_reauth_valid(request):
                target = f"{reverse('console:reauth')}?next={quote(request.get_full_path())}"
                return redirect(target)
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


def console_counts() -> dict[str, int]:
    return {
        "open_reports": Report.objects.filter(
            status__in=[Report.Status.OPEN, Report.Status.TRIAGED]
        ).count(),
        "disputed_escrows": EscrowOrder.objects.filter(
            status=EscrowOrder.Status.DISPUTED
        ).count(),
        "failed_outbox": OutboxEvent.objects.filter(
            status=OutboxEvent.Status.FAILED
        ).count(),
    }


def console_context(request, *, nav: str, feedback: dict | None = None, **extra) -> dict:
    ctx = {
        "nav": nav,
        "feedback": feedback,
        "console_reauth_valid": is_reauth_valid(request),
        "console_counts": console_counts(),
    }
    ctx.update(extra)
    return ctx


def rate_limit_response() -> HttpResponse:
    resp = HttpResponse("操作过于频繁，请稍后再试。", status=429)
    resp["Retry-After"] = "60"
    return resp
