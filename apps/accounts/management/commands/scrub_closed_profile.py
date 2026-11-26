from uuid import uuid4

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Profile, User
from apps.media.models import Asset
from apps.siteconfig.models import ChangeLog


class Command(BaseCommand):
    help = "Preview or remove identifying profile fields for one reviewed closed account."

    def add_arguments(self, parser):
        parser.add_argument("user_id", type=int)
        parser.add_argument("--actor", required=True)
        parser.add_argument("--reason", required=True, help="Non-sensitive review reference.")
        parser.add_argument("--apply", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        user_id = options["user_id"]
        reason = options["reason"].strip()
        if not 0 < user_id < 2**63 or not reason or len(reason) > 500:
            raise CommandError("Provide a valid account ID and review reference.")
        actor = (
            User.objects.select_for_update()
            .filter(
                username=options["actor"],
                is_superuser=True,
                is_active=True,
            )
            .first()
        )
        if actor is None:
            raise CommandError("An active superuser is required.")
        user = (
            User.objects.select_for_update()
            .filter(
                pk=user_id,
                status=User.Status.CLOSED,
                is_active=False,
                is_superuser=False,
                closed_at__isnull=False,
            )
            .first()
        )
        if user is None:
            raise CommandError("Only closed member accounts are eligible.")
        already_scrubbed = ChangeLog.objects.filter(
            subject="closed_profile_scrubbed",
            new_values__user_id=user_id,
        ).exists()
        identities = SocialAccount.objects.filter(user=user)
        tokens = SocialToken.objects.filter(account__in=identities)
        payloads = identities.exclude(extra_data={})
        if already_scrubbed and not (tokens.exists() or payloads.exists()):
            return "Profile was already scrubbed."
        if not options["apply"]:
            return "Eligible closed profile: 1. Add --apply to remove profile identifiers."
        if not already_scrubbed:
            identifier = uuid4().hex
            user.username = f"closed_{identifier[:16]}"
            user.email = f"closed-{identifier}@account.invalid"
            user.first_name = user.last_name = ""
            user.save(update_fields=["username", "email", "first_name", "last_name", "updated_at"])
            Profile.objects.filter(user=user).delete()
            EmailAddress.objects.filter(user=user).delete()
            Asset.objects.filter(owner=user, purpose=Asset.Purpose.AVATAR).exclude(
                status=Asset.Status.DELETED,
            ).update(status=Asset.Status.DELETED, deleted_at=timezone.now())
        tokens.delete()
        # Preserve the subject reservation while removing the provider profile payload.
        payloads.update(extra_data={})
        ChangeLog.objects.create(
            actor=actor,
            subject="closed_profile_scrubbed",
            new_values={"user_id": user_id},
            reason=reason,
        )
        return "Closed profile scrubbed."
