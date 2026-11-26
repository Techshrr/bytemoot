from django.conf import settings
from django.db import DatabaseError
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers

from apps.siteconfig.indexing import indexing_enabled
from apps.siteconfig.models import SiteSettings

PUBLIC_INDEXABLE_VIEWS = {"home", "node-directory", "node-detail", "topic-detail", "member-profile"}


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response['Content-Security-Policy'] = (
            "default-src 'self'; object-src 'none'; base-uri 'self'; "
            "frame-ancestors 'none'; form-action 'self'"
        )
        match = request.resolver_match
        if match is not None and match.view_name == "search":
            response["Referrer-Policy"] = "no-referrer"
        if (
            response.status_code != 200 or request.method not in {"GET", "HEAD"}
            or match is None or match.view_name not in PUBLIC_INDEXABLE_VIEWS
            or not indexing_enabled()
        ):
            response["X-Robots-Tag"] = "noindex, nofollow"
        return response


class MaintenanceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        probes = (reverse("health-live"), reverse("health-ready"), reverse("robots"))
        if not settings.CHECK_SITE_MAINTENANCE or request.path in probes:
            return self.get_response(request)
        try:
            maintenance = SiteSettings.objects.filter(pk=1, maintenance_mode=True).exists()
        except DatabaseError:
            maintenance = True
        if not maintenance:
            return self.get_response(request)
        response = render(request, "web/maintenance.html", status=503)
        response["Retry-After"] = "300"
        add_never_cache_headers(response)
        return response
