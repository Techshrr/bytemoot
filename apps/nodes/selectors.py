from django.db.models import Prefetch, Q

from .models import Group, Node, NodeSlugAlias


def public_node_filter(prefix=""):
    return Q(**{
        f"{prefix}group__status": Group.Status.ACTIVE,
        f"{prefix}status__in": [Node.Status.ACTIVE, Node.Status.READ_ONLY],
    })


def public_nodes():
    return Node.objects.filter(public_node_filter())


def public_alias_target(slug):
    return (
        NodeSlugAlias.objects.filter(public_node_filter("node__"), pk=slug)
        .values_list("node__slug", flat=True)
        .first()
    )


def public_groups():
    return (
        Group.objects.filter(status=Group.Status.ACTIVE)
        .order_by("sort_order", "pk")
        .prefetch_related(
            Prefetch(
                "nodes",
                queryset=public_nodes().order_by("sort_order", "pk"),
                to_attr="visible_nodes",
            )
        )
    )
