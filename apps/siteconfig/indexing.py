from django.conf import settings
from django.db import DatabaseError

from .models import SiteSettings


def indexing_enabled():
    if not settings.ALLOW_ROBOTS_INDEXING:
        return False
    try:
        return SiteSettings.objects.filter(
            pk=1, robots_indexing_enabled=True, maintenance_mode=False,
        ).exists()
    except DatabaseError:
        return False
