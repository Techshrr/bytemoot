from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.closure import expire_pending_accounts


class Command(BaseCommand):
    help = "Preview or close expired PENDING_VERIFICATION accounts without refunding invitations."

    def add_arguments(self, parser):
        parser.add_argument("--actor", required=True)
        parser.add_argument("--reason", required=True, help="Non-sensitive audit reference.")
        parser.add_argument("--older-than-hours", type=int, default=72)
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            result = expire_pending_accounts(
                actor_username=options["actor"],
                reason=options["reason"],
                older_than_hours=options["older_than_hours"],
                limit=options["limit"],
                apply=options["apply"],
            )
        except (PermissionDenied, ValidationError) as exc:
            message = exc.messages[0] if isinstance(exc, ValidationError) else str(exc)
            raise CommandError(message) from None
        if not options["apply"]:
            return (
                f"Eligible expired pending accounts: {result['eligible']}. "
                "Add --apply to close them without releasing invitations."
            )
        return f"Closed expired pending accounts: {result['closed']}."
