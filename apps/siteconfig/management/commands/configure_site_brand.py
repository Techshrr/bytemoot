from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.siteconfig.models import ChangeLog, SiteSettings


class Command(BaseCommand):
    help = "Update the public site's name and description."

    def add_arguments(self, parser):
        parser.add_argument("--actor", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--description", required=True)
        parser.add_argument("--reason", required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        actor = (
            User.objects.select_for_update()
            .filter(
                username=options["actor"],
                is_active=True,
                is_superuser=True,
            )
            .first()
        )
        if actor is None:
            raise CommandError("An active superuser is required.")
        name, description, reason = (
            options[key].strip() for key in ("name", "description", "reason")
        )
        if not 0 < len(name) <= 80 or not 0 < len(description) <= 200 or not 0 < len(reason) <= 500:
            raise CommandError("Invalid site name, description or change reason.")
        site, _ = SiteSettings.objects.select_for_update().get_or_create(pk=1)
        before = {"site_name": site.site_name, "site_description": site.site_description}
        after = {"site_name": name, "site_description": description}
        if before == after:
            return "Site branding already matches."
        site.site_name, site.site_description, site.updated_by = name, description, actor
        site.save(update_fields=["site_name", "site_description", "updated_by", "updated_at"])
        ChangeLog.objects.create(
            actor=actor,
            subject="site_settings",
            old_values=before,
            new_values=after,
            reason=reason,
        )
        return "Site branding saved."
