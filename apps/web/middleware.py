from django.conf import settings
from django.db import DatabaseError
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers

from apps.accounts.models import User
from apps.accounts.turnstile import turnstile_enabled
from apps.siteconfig.indexing import indexing_enabled
from apps.siteconfig.models import SiteSettings

PUBLIC_INDEXABLE_VIEWS = {
    "home",
    "node-directory",
    "node-detail",
    "topic-detail",
    "member-profile",
    "featured-topics",
    "about",
    "terms",
    "privacy",
    "partners-directory",
    "escrow-hub",
    "llms-txt",
    "llms-full-txt",
}
TURNSTILE_VIEW_NAMES = {
    "login",
    "login-code",
    "signup",
    "recover-account",
    "resend-verification",
    "new-topic",
}
_NOISY_FEED_PARAMS = ("filter", "sort", "hide_done", "author_only")
OAUTH_FORM_ACTION_ORIGINS = {
    "google": "https://accounts.google.com",
    "github": "https://github.com",
}


def is_maintenance_active() -> bool:
    """Return True if site maintenance is active (fail-closed on DB errors)."""
    if not settings.CHECK_SITE_MAINTENANCE:
        return False
    try:
        return SiteSettings.objects.filter(pk=1, maintenance_mode=True).exists()
    except DatabaseError:
        return True


def is_active_superuser(user) -> bool:
    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_active", False)
        and getattr(user, "status", "") == User.Status.ACTIVE
        and getattr(user, "is_superuser", False)
    )


def render_maintenance_response(request):
    response = render(
        request,
        "web/maintenance.html",
        {"can_recover_console": is_active_superuser(getattr(request, "user", None))},
        status=503,
    )
    response["Retry-After"] = "300"
    add_never_cache_headers(response)
    return response


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        match = request.resolver_match
        form_action = "'self'"
        if match is not None and match.view_name in {"oauth-start", "oauth-connect"}:
            provider = match.kwargs.get("provider")
            origin = OAUTH_FORM_ACTION_ORIGINS.get(provider)
            if origin:
                form_action = f"'self' {origin}"
        if (
            turnstile_enabled()
            and match is not None
            and match.view_name in TURNSTILE_VIEW_NAMES
        ):
            response['Content-Security-Policy'] = (
                "default-src 'self'; "
                "script-src 'self' https://challenges.cloudflare.com; "
                "frame-src https://challenges.cloudflare.com; "
                "connect-src 'self' https://challenges.cloudflare.com; "
                "object-src 'none'; base-uri 'self'; "
                f"frame-ancestors 'none'; form-action {form_action}"
            )
        else:
            response['Content-Security-Policy'] = (
                "default-src 'self'; object-src 'none'; base-uri 'self'; "
                f"frame-ancestors 'none'; form-action {form_action}"
            )
        if match is not None and match.view_name == "search":
            response["Referrer-Policy"] = "no-referrer"
        elif match is not None and (
            match.app_name == "console"
            or match.view_name in {
                "manage-registration", "manage-invitations",
                "manage-directory", "manage-announcements",
            }
        ):
            response["Referrer-Policy"] = "same-origin"
            add_never_cache_headers(response)
        if (
            response.status_code != 200 or request.method not in {"GET", "HEAD"}
            or match is None or match.view_name not in PUBLIC_INDEXABLE_VIEWS
            or not indexing_enabled()
        ):
            response["X-Robots-Tag"] = "noindex, nofollow"
        elif any(request.GET.get(p) for p in _NOISY_FEED_PARAMS):
            response["X-Robots-Tag"] = "noindex, follow"
        return response


class MaintenanceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        probes = (reverse("health-live"), reverse("health-ready"), reverse("robots"))
        if request.path in probes or not is_maintenance_active():
            return self.get_response(request)

        # Keep controlled superuser recovery accessible; keep OTP & ordinary access blocked (503).
        user = getattr(request, "user", None)
        if is_active_superuser(user) and (
            request.path.startswith("/console/")
            or request.path.startswith("/manage/")
            or request.path == reverse("logout")
        ):
            return self.get_response(request)
        if request.path == reverse("login"):
            return self.get_response(request)
        if getattr(user, "is_authenticated", False) and request.path == reverse("logout"):
            return self.get_response(request)
        return render_maintenance_response(request)
