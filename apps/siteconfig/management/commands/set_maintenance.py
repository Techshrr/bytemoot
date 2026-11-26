from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.siteconfig.models import ChangeLog, SiteSettings


class Command(BaseCommand):
    help = "Enable or disable the audited site maintenance switch."

    def add_arguments(self, parser):
        parser.add_argument("mode", choices=["on", "off"])
        parser.add_argument("--actor", required=True)
        parser.add_argument("--reason", required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        reason = options["reason"].strip()
        actor = User.objects.select_for_update().filter(
            username=options["actor"], is_active=True, is_superuser=True,
        ).first()
        if actor is None or not 0 < len(reason) <= 500:
            raise CommandError("Provide an active superuser and a change reason.")
        site, _ = SiteSettings.objects.select_for_update().get_or_create(pk=1)
        previous, enabled = site.maintenance_mode, options["mode"] == "on"
        if previous == enabled:
            return "Maintenance setting already matches."
        site.maintenance_mode, site.updated_by = enabled, actor
        site.save(update_fields=["maintenance_mode", "updated_by", "updated_at"])
        ChangeLog.objects.create(
            actor=actor, subject="site_settings",
            old_values={"maintenance_mode": previous}, new_values={"maintenance_mode": enabled},
            reason=reason,
        )
        return "Maintenance setting saved."
