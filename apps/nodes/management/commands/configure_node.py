from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, connection, transaction

from apps.accounts.models import User
from apps.nodes.models import SLUG_PATTERN, Group, Node, NodeSlugAlias
from apps.siteconfig.models import ChangeLog


class Command(BaseCommand):
    help = "Create or update a node group or node using its stable slug."

    def add_arguments(self, parser):
        parser.add_argument("kind", choices=["group", "node"])
        parser.add_argument("slug")
        parser.add_argument("--actor", required=True)
        parser.add_argument("--reason", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--status", required=True, choices=Node.Status.values)
        parser.add_argument("--sort-order", required=True, type=int)
        parser.add_argument("--group")
        parser.add_argument("--description", default="")
        parser.add_argument("--rename-to")

    @transaction.atomic
    def handle(self, *args, **options):
        import re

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
            raise CommandError("An active superuser must be specified.")
        reason, slug = options["reason"].strip(), options["slug"]
        if not reason or len(reason) > 500 or not re.fullmatch(SLUG_PATTERN, slug):
            raise CommandError("Provide a valid slug and a reason of up to 500 characters.")
        is_node = options["kind"] == "node"
        new_slug = options["rename_to"]
        if not is_node and (options["group"] or options["description"] or new_slug is not None):
            raise CommandError("Group, description and rename options apply to nodes.")
        if new_slug is not None and not re.fullmatch(SLUG_PATTERN, new_slug):
            raise CommandError("Provide a valid destination slug.")
        if is_node:
            # Serialize slug reservations across the current-node and alias tables.
            with connection.cursor() as cursor:
                cursor.execute("LOCK TABLE nodes_node_slug_alias IN SHARE ROW EXCLUSIVE MODE")
        model = Node if is_node else Group
        record = model.objects.select_for_update().filter(slug=slug).first()
        if new_slug is not None and record is None:
            raise CommandError("Specify the current slug of an existing node.")
        target_slug = new_slug or slug
        if is_node and NodeSlugAlias.objects.filter(pk=target_slug).exists():
            raise CommandError("This slug is reserved by a historical node link.")
        changes = {
            "name": options["name"].strip(),
            "status": options["status"],
            "sort_order": options["sort_order"],
        }
        if is_node:
            group = Group.objects.select_for_update().filter(slug=options["group"]).first()
            if group is None:
                raise CommandError("Specify an existing group for the node.")
            changes.update(group_id=group.pk, description=options["description"].strip())
        before = {field: getattr(record, field) for field in changes} if record else {}
        if record is not None:
            before["slug"] = record.slug
        record = record or model(slug=slug)
        record.slug = target_slug
        for field, value in changes.items():
            setattr(record, field, value)
        try:
            record.full_clean()
            record.save()
            if target_slug != slug:
                NodeSlugAlias.objects.create(slug=slug, node=record)
        except (IntegrityError, ValidationError):
            raise CommandError(
                "The change failed validation or conflicts with another edit."
            ) from None
        ChangeLog.objects.create(
            actor=actor,
            subject=f"nodes_{options['kind']}",
            old_values=before,
            new_values={"slug": target_slug, **changes},
            reason=reason,
        )
        return f"Saved {options['kind']} {target_slug}."
