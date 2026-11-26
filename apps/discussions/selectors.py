from django.db.models import Q

from apps.nodes.selectors import public_node_filter

from .models import Topic


def public_topic_filter():
    return public_node_filter("node__") & Q(status=Topic.Status.PUBLISHED)


def public_topics():
    return (
        Topic.objects.filter(public_topic_filter())
        .select_related("node", "author")
        .order_by("-is_pinned", "-last_activity_at", "-pk")
    )
