from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.siteconfig.models import ChangeLog, SiteSettings


class Command(BaseCommand):
    help = "Record an audited change to the public search indexing policy."

    def add_arguments(self, parser):
        parser.add_argument("mode", choices=["allow", "deny"])
        parser.add_argument("--actor", required=True)
        parser.add_argument("--reason", required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        enabled = options["mode"] == "allow"
        if enabled and not settings.ALLOW_ROBOTS_INDEXING:
            raise CommandError("This environment has not enabled search indexing.")
        reason = options["reason"].strip()
        actor = User.objects.select_for_update().filter(
            username=options["actor"], is_active=True, is_superuser=True,
        ).first()
        if actor is None or not 0 < len(reason) <= 500:
            raise CommandError("Provide an active superuser and a change reason.")
        site, _ = SiteSettings.objects.select_for_update().get_or_create(pk=1)
        previous = site.robots_indexing_enabled
        if previous == enabled:
            return "Search indexing policy already matches."
        site.robots_indexing_enabled, site.updated_by = enabled, actor
        site.save(update_fields=["robots_indexing_enabled", "updated_by", "updated_at"])
        ChangeLog.objects.create(
            actor=actor, subject="site_settings", old_values={"robots_indexing_enabled": previous},
            new_values={"robots_indexing_enabled": enabled}, reason=reason,
        )
        return "Search indexing policy saved."
