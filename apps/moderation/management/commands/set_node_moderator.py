from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.moderation.services import set_node_moderator
from apps.nodes.models import Node


class Command(BaseCommand):
    help = "Grant or revoke a member's moderator role for a single node."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["grant", "revoke"])
        parser.add_argument("--actor", required=True)
        parser.add_argument("--user", required=True)
        parser.add_argument("--node", required=True)

    def handle(self, *args, **options):
        try:
            actor = User.objects.get(username=options["actor"])
            user = User.objects.get(username=options["user"])
            node = Node.objects.get(slug=options["node"])
            set_node_moderator(
                actor_id=actor.pk, user_id=user.pk, node_id=node.pk,
                enabled=options["action"] == "grant",
            )
        except (User.DoesNotExist, Node.DoesNotExist, PermissionDenied, ValidationError):
            raise CommandError("Role change refused. Check the actor, member and node.") from None
