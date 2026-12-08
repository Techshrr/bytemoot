from types import SimpleNamespace

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Subquery
from django.utils.functional import SimpleLazyObject

from apps.accounts.turnstile import turnstile_enabled, turnstile_site_key
from apps.siteconfig.models import RegistrationPolicy, SiteAnnouncement, SiteSettings
from apps.web.client_address import client_address


def load_site_and_announcement():
    ann_qs = SiteAnnouncement.objects.filter(is_active=True).order_by("-updated_at", "-pk")
    try:
        row = (
            RegistrationPolicy.objects.filter(pk=1)
            .annotate(
                site_name=Subquery(SiteSettings.objects.filter(pk=1).values("site_name")[:1]),
                site_desc=Subquery(
                    SiteSettings.objects.filter(pk=1).values("site_description")[:1]
                ),
                site_keywords=Subquery(
                    SiteSettings.objects.filter(pk=1).values("site_keywords")[:1]
                ),
                site_footer_notice=Subquery(
                    SiteSettings.objects.filter(pk=1).values("footer_notice")[:1]
                ),
                site_legal_version=Subquery(
                    SiteSettings.objects.filter(pk=1).values("legal_version")[:1]
                ),
                site_allow_indexing=Subquery(
                    SiteSettings.objects.filter(pk=1).values("robots_indexing_enabled")[:1]
                ),
                site_maintenance_mode=Subquery(
                    SiteSettings.objects.filter(pk=1).values("maintenance_mode")[:1]
                ),
                ann_id=Subquery(ann_qs.values("pk")[:1]),
                ann_title=Subquery(ann_qs.values("title")[:1]),
                ann_body=Subquery(ann_qs.values("body_md")[:1]),
                ann_level=Subquery(ann_qs.values("level")[:1]),
                ann_show_banner=Subquery(ann_qs.values("show_banner")[:1]),
                ann_show_modal=Subquery(ann_qs.values("show_modal")[:1]),
                ann_version=Subquery(ann_qs.values("version")[:1]),
                ann_updated_at=Subquery(ann_qs.values("updated_at")[:1]),
            )
            .values(
                "mode",
                "site_name",
                "site_desc",
                "site_keywords",
                "site_footer_notice",
                "site_legal_version",
                "site_allow_indexing",
                "site_maintenance_mode",
                "ann_id",
                "ann_title",
                "ann_body",
                "ann_level",
                "ann_show_banner",
                "ann_show_modal",
                "ann_version",
                "ann_updated_at",
            )
            .first()
        )
        if row:
            site = SimpleNamespace(
                site_name=row["site_name"] or "ByteMoot",
                site_description=row["site_desc"] or "极客技术、基础设施测评与可信资源交易社区",
                site_keywords=row["site_keywords"] or "",
                footer_notice=row["site_footer_notice"] or "",
                legal_version=row["site_legal_version"] or "v1.0-draft",
                reg_mode=row["mode"] or RegistrationPolicy.Mode.CLOSED,
                indexing_enabled=bool(
                    getattr(settings, "ALLOW_ROBOTS_INDEXING", False)
                    and row["site_allow_indexing"]
                ),
                maintenance_mode=bool(row["site_maintenance_mode"]),
            )
            ann = None
            if row["ann_id"] is not None:
                ann = SiteAnnouncement(
                    id=row["ann_id"],
                    title=row["ann_title"] or "",
                    body_md=row["ann_body"] or "",
                    level=row["ann_level"] or SiteAnnouncement.Level.INFO,
                    show_banner=bool(row["ann_show_banner"]),
                    show_modal=bool(row["ann_show_modal"]),
                    is_active=True,
                    version=row["ann_version"] or 1,
                )
                ann.updated_at = row["ann_updated_at"]
            return site, ann
    except DatabaseError:
        pass
    return (
        SimpleNamespace(
            site_name="ByteMoot",
            site_description="极客技术、基础设施测评与可信资源交易社区",
            site_keywords="",
            footer_notice="",
            legal_version="v1.0-draft",
            reg_mode=RegistrationPolicy.Mode.CLOSED,
            indexing_enabled=False,
            maintenance_mode=False,
        ),
        None,
    )


def load_site_context():
    site, _ = load_site_and_announcement()
    return site


def site_settings(request):
    return {
        "site": SimpleLazyObject(load_site_context),
        "client_ip": SimpleLazyObject(lambda: client_address(request)),
        "turnstile_site_key": turnstile_site_key() if turnstile_enabled() else "",
        "page_canonical_url": SimpleLazyObject(lambda: request.build_absolute_uri(request.path)),
    }
