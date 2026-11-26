from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.siteconfig.models import ChangeLog


class Command(BaseCommand):
    help = "Suspend or restore an ordinary account with an audit reason."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("action", choices=("suspend", "restore"))
        parser.add_argument("--actor", required=True)
        parser.add_argument("--reason", required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        reason = options["reason"].strip()
        if not reason or len(reason) > 500:
            raise CommandError("Provide a reason of 1 to 500 characters.")
        actor = User.objects.select_for_update().filter(
            username=options["actor"], is_superuser=True, is_active=True,
        ).first()
        if actor is None:
            raise CommandError("Specify an active superuser.")
        states = User.Status
        suspend = options["action"] == "suspend"
        before, after = (states.ACTIVE, states.SUSPENDED) if suspend else (
            states.SUSPENDED, states.ACTIVE,
        )
        user = User.objects.select_for_update().filter(
            username=options["username"], is_staff=False, is_superuser=False,
            status__in=[before, after],
        ).first()
        if user is None:
            raise CommandError("No eligible ordinary account found.")
        if user.status == after:
            return "Account already has the requested status."
        user.status = after
        user.is_active = not suspend
        user.revoke_sessions()
        user.save(update_fields=["status", "is_active", "session_revision", "updated_at"])
        ChangeLog.objects.create(
            actor=actor, subject="account_suspension",
            old_values={"status": before},
            new_values={"user_id": user.pk, "status": after}, reason=reason,
        )
        return f"Account status set to {after}."
