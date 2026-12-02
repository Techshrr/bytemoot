from django.db import DatabaseError
from django.utils.functional import SimpleLazyObject

from apps.siteconfig.models import SiteSettings


def _load_site_settings():
    try:
        return SiteSettings.objects.filter(pk=1).first() or SiteSettings()
    except DatabaseError:
        return SiteSettings()


def site_settings(request):
    return {"site": SimpleLazyObject(_load_site_settings)}
