from django.core.exceptions import PermissionDenied
from django.db import transaction

from apps.accounts.models import User
from apps.discussions.selectors import public_topics
from apps.nodes.selectors import public_nodes

from .models import Bookmark, NodeFollow, TopicFollow


@transaction.atomic
def set_bookmarked(*, user_id, topic_id, saved):
    _set_topic_relation(Bookmark, user_id, topic_id, saved)


@transaction.atomic
def set_topic_followed(*, user_id, topic_id, followed):
    _set_topic_relation(TopicFollow, user_id, topic_id, followed)


def _set_topic_relation(model, user_id, topic_id, saved):
    if not User.objects.select_for_update().filter(pk=user_id, is_active=True).exists():
        raise PermissionDenied()
    if saved:
        if not public_topics().filter(pk=topic_id).exists():
            raise PermissionDenied()
        model.objects.get_or_create(user_id=user_id, topic_id=topic_id)
    else:
        model.objects.filter(user_id=user_id, topic_id=topic_id).delete()


def visible_bookmarks(user_id):
    return (
        Bookmark.objects.filter(user_id=user_id, topic__in=public_topics())
        .select_related("topic__node")
        .order_by("-created_at", "-pk")
    )


@transaction.atomic
def set_node_followed(*, user_id, node_id, followed):
    if not User.objects.select_for_update().filter(pk=user_id, is_active=True).exists():
        raise PermissionDenied()
    if followed:
        if not public_nodes().filter(pk=node_id).exists():
            raise PermissionDenied()
        NodeFollow.objects.get_or_create(user_id=user_id, node_id=node_id)
    else:
        NodeFollow.objects.filter(user_id=user_id, node_id=node_id).delete()


def visible_node_follows(user_id):
    return (
        NodeFollow.objects.filter(user_id=user_id, node__in=public_nodes())
        .select_related("node")
        .order_by("-created_at", "-pk")
    )
