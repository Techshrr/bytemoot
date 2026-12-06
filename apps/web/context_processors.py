from types import SimpleNamespace

from django.db import DatabaseError
from django.db.models import Subquery
from django.utils.functional import SimpleLazyObject

from apps.siteconfig.models import RegistrationPolicy, SiteSettings
from apps.web.client_address import client_address


def load_site_context():
    try:
        row = (
            RegistrationPolicy.objects.filter(pk=1)
            .annotate(
                site_name=Subquery(SiteSettings.objects.filter(pk=1).values("site_name")[:1]),
                site_desc=Subquery(
                    SiteSettings.objects.filter(pk=1).values("site_description")[:1]
                ),
            )
            .values("mode", "site_name", "site_desc")
            .first()
        )
        if row:
            return SimpleNamespace(
                site_name=row["site_name"] or "ByteMoot",
                site_description=row["site_desc"] or "技术讨论社区",
                reg_mode=row["mode"] or RegistrationPolicy.Mode.CLOSED,
            )
    except DatabaseError:
        pass
    return SimpleNamespace(
        site_name="ByteMoot",
        site_description="技术讨论社区",
        reg_mode=RegistrationPolicy.Mode.CLOSED,
    )


def site_settings(request):
    return {
        "site": SimpleLazyObject(load_site_context),
        "client_ip": SimpleLazyObject(lambda: client_address(request)),
    }
