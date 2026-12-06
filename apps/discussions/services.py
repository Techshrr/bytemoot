from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.nodes.models import Group, Node
from apps.notifications.models import OutboxEvent

from .models import Reply, ReplyRevision, Topic, TopicRevision

EDIT_WINDOW = timedelta(hours=1)


class EditConflict(Exception):
    pass


def _normalize_kind_and_status(kind, resolution_status):
    resolved_kind = kind or Topic.Kind.DISCUSSION
    resolved_status = resolution_status or Topic.ResolutionStatus.OPEN
    if resolved_kind not in Topic.Kind.values:
        raise ValidationError("Invalid topic kind.")
    if resolved_status not in Topic.ResolutionStatus.values:
        raise ValidationError("Invalid topic resolution status.")
    return resolved_kind, resolved_status


@transaction.atomic
def publish_topic(
    *,
    author_id,
    node_id,
    title,
    body_md,
    kind=Topic.Kind.DISCUSSION,
    resolution_status=Topic.ResolutionStatus.OPEN,
):
    title, body_md = title.strip(), body_md.strip()
    if not title or len(title) > 180 or not body_md or len(body_md) > 30000:
        raise ValidationError("Invalid topic content.")
    resolved_kind, resolved_status = _normalize_kind_and_status(kind, resolution_status)
    author = (
        User.objects.select_for_update()
        .filter(
            pk=author_id,
            status=User.Status.ACTIVE,
            is_active=True,
        )
        .first()
    )
    if author is None:
        raise PermissionDenied()
    node = Node.objects.select_for_update().filter(pk=node_id, status=Node.Status.ACTIVE).first()
    if (
        node is None
        or not Group.objects.select_for_update()
        .filter(
            pk=node.group_id,
            status=Group.Status.ACTIVE,
        )
        .exists()
    ):
        raise PermissionDenied()
    topic = Topic.objects.create(
        node=node,
        author=author,
        title=title,
        body_md=body_md,
        kind=resolved_kind,
        resolution_status=resolved_status,
    )
    TopicRevision.objects.create(
        topic=topic,
        editor=author,
        version=1,
        title=title,
        body_md=body_md,
    )
    return topic


@transaction.atomic
def publish_reply(*, author_id, node_id, topic_id, body_md, reply_to_id=None):
    body_md = body_md.strip()
    if not body_md or len(body_md) > 30000:
        raise ValidationError("Invalid reply body.")
    if (
        not User.objects.select_for_update()
        .filter(
            pk=author_id,
            status=User.Status.ACTIVE,
            is_active=True,
        )
        .exists()
    ):
        raise PermissionDenied()
    node = Node.objects.select_for_update().filter(pk=node_id, status=Node.Status.ACTIVE).first()
    if (
        node is None
        or not Group.objects.select_for_update()
        .filter(
            pk=node.group_id,
            status=Group.Status.ACTIVE,
        )
        .exists()
    ):
        raise PermissionDenied()
    topic = (
        Topic.objects.select_for_update()
        .filter(
            pk=topic_id,
            node=node,
            status=Topic.Status.PUBLISHED,
            is_locked=False,
        )
        .first()
    )
    if topic is None:
        raise PermissionDenied()
    if (
        reply_to_id is not None
        and not topic.replies.filter(
            pk=reply_to_id,
            status=Topic.Status.PUBLISHED,
            floor_no__lt=topic.next_floor_no,
        ).exists()
    ):
        raise ValidationError("Invalid reply reference.")
    reply = Reply.objects.create(
        topic=topic,
        author_id=author_id,
        reply_to_id=reply_to_id,
        floor_no=topic.next_floor_no,
        body_md=body_md,
    )
    ReplyRevision.objects.create(reply=reply, editor_id=author_id, version=1, body_md=body_md)
    topic.next_floor_no += 1
    topic.reply_count += 1
    topic.last_activity_at = timezone.now()
    topic.save(update_fields=["next_floor_no", "reply_count", "last_activity_at", "updated_at"])
    OutboxEvent.objects.create(
        event_type="discussion.reply_created.v1",
        aggregate_type="reply",
        aggregate_id=reply.pk,
        payload={"reply_id": reply.pk, "topic_id": topic.pk},
        idempotency_key=f"discussion-reply-created:{reply.pk}",
    )
    return reply


def can_edit(post, topic, author_id):
    return (
        post.author_id == author_id
        and post.status == Topic.Status.PUBLISHED
        and topic.status == Topic.Status.PUBLISHED
        and not topic.is_locked
        and topic.node.status == Node.Status.ACTIVE
        and topic.node.group.status == Group.Status.ACTIVE
        and timezone.now() < post.created_at + EDIT_WINDOW
    )


def _lock_editable_post(author_id, topic_id, node_id, reply_id):
    if not User.objects.select_for_update().filter(pk=author_id, is_active=True).exists():
        raise PermissionDenied()
    node = Node.objects.select_for_update().filter(pk=node_id).first()
    if node is None:
        raise PermissionDenied()
    node.group = Group.objects.select_for_update().get(pk=node.group_id)
    topic = Topic.objects.select_for_update().filter(pk=topic_id, node=node).first()
    if topic is None:
        raise PermissionDenied()
    topic.node = node
    post = (
        topic
        if reply_id is None
        else Reply.objects.select_for_update()
        .filter(
            topic=topic,
            pk=reply_id,
        )
        .first()
    )
    if post is None or not can_edit(post, topic, author_id):
        raise PermissionDenied()
    return topic, post


def refresh_reply_summary(topic):
    """Refresh the public reply counters with the topic row locked."""
    replies = topic.replies.filter(status=Topic.Status.PUBLISHED)
    topic.reply_count = replies.count()
    topic.last_activity_at = (
        replies.order_by("-floor_no").values_list("created_at", flat=True).first()
        or topic.created_at
    )
    topic.save(update_fields=["reply_count", "last_activity_at", "updated_at"])


@transaction.atomic
def delete_post(*, author_id, topic_id, node_id, version, reply_id=None):
    topic, post = _lock_editable_post(author_id, topic_id, node_id, reply_id)
    if post.version != version:
        raise EditConflict()
    post.status = Topic.Status.DELETED
    post.save(update_fields=["status"] if reply_id else ["status", "updated_at"])
    if reply_id is not None:
        refresh_reply_summary(topic)


@transaction.atomic
def edit_post(
    *,
    author_id,
    topic_id,
    node_id,
    version,
    body_md,
    title=None,
    reason="",
    reply_id=None,
    kind=None,
    resolution_status=None,
):
    body_md, reason = body_md.strip(), reason.strip()
    if not body_md or len(body_md) > 30000 or len(reason) > 300:
        raise ValidationError("Invalid edit content.")
    topic, post = _lock_editable_post(author_id, topic_id, node_id, reply_id)
    if reply_id is None:
        revisions, target = TopicRevision, {"topic": topic}
        title = (title or "").strip()
        if not title or len(title) > 180:
            raise ValidationError("Invalid title.")
        previous, changes = {"title": topic.title}, {"title": title}
        if kind is not None and kind != "":
            if kind not in Topic.Kind.values:
                raise ValidationError("Invalid topic kind.")
            changes["kind"] = kind
        if resolution_status is not None and resolution_status != "":
            if resolution_status not in Topic.ResolutionStatus.values:
                raise ValidationError("Invalid topic resolution status.")
            changes["resolution_status"] = resolution_status
    else:
        revisions, target = ReplyRevision, {"reply": post}
        previous, changes = {}, {"edited_at": timezone.now()}
    if post.version != version:
        raise EditConflict()
    revisions.objects.get_or_create(
        **target,
        version=version,
        defaults={"editor_id": author_id, "body_md": post.body_md, **previous},
    )
    changes.update(body_md=body_md, version=version + 1)
    for field, value in changes.items():
        setattr(post, field, value)
    post.save(update_fields=[*changes, *(["updated_at"] if reply_id is None else [])])
    snapshot = {"title": title} if reply_id is None else {}
    revisions.objects.create(
        **target,
        **snapshot,
        version=post.version,
        editor_id=author_id,
        body_md=body_md,
        reason=reason,
    )
    return post


@transaction.atomic
def update_topic_resolution(*, actor_id, topic_id, resolution_status, can_moderate=False):
    """Update a published topic's trade/resolution state under row locks."""
    if resolution_status not in Topic.ResolutionStatus.values:
        raise ValidationError("Invalid topic resolution status.")
    actor = (
        User.objects.select_for_update()
        .filter(pk=actor_id, status=User.Status.ACTIVE, is_active=True)
        .first()
    )
    if actor is None:
        raise PermissionDenied()
    topic = Topic.objects.filter(pk=topic_id).only("pk", "node_id").first()
    if topic is None:
        raise PermissionDenied()
    node = (
        Node.objects.select_for_update()
        .filter(pk=topic.node_id, status=Node.Status.ACTIVE)
        .first()
    )
    if (
        node is None
        or not Group.objects.select_for_update()
        .filter(pk=node.group_id, status=Group.Status.ACTIVE)
        .exists()
    ):
        raise PermissionDenied()
    topic = (
        Topic.objects.select_for_update()
        .filter(pk=topic_id, node=node, status=Topic.Status.PUBLISHED, is_locked=False)
        .first()
    )
    if topic is None:
        raise PermissionDenied()
    if topic.author_id != actor_id and not can_moderate:
        raise PermissionDenied()
    topic.resolution_status = resolution_status
    topic.save(update_fields=["resolution_status", "updated_at"])
    return topic
