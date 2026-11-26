from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, transaction
from django.db.models import Q

from apps.accounts.models import User
from apps.discussions.models import Reply, Topic
from apps.discussions.selectors import public_topics
from apps.discussions.services import can_edit
from apps.nodes.models import Group, Node

from .images import normalize_image
from .models import Asset, AttachmentLink
from .storage import discard_uncommitted_object, media_storage


def visible_attachments():
    topics = public_topics()
    return AttachmentLink.objects.filter(
        asset__status=Asset.Status.ACTIVE,
        asset__purpose=Asset.Purpose.ATTACHMENT,
        asset__mime_type="image/png",
    ).filter(Q(topic__in=topics) | Q(reply__topic__in=topics, reply__status=Topic.Status.PUBLISHED))


def attach_image(*, user_id, node_id, topic_id, reply_id, upload):
    source, width, height = normalize_image(upload, max_side=1600)
    storage = media_storage()
    key = f"attachment/{uuid4().hex}"
    stat = storage.put_stream(key, source)
    try:
        with transaction.atomic(durable=True):
            if not User.objects.select_for_update().filter(pk=user_id, is_active=True).exists():
                raise PermissionDenied()
            node = Node.objects.select_for_update().get(pk=node_id)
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
                    pk=reply_id,
                    topic=topic,
                )
                .first()
            )
            if post is None or not can_edit(post, topic, user_id):
                raise PermissionDenied()
            if post.attachments.filter(asset__status=Asset.Status.ACTIVE).count() >= 4:
                raise ValidationError("每条内容最多附加四张图片。")
            asset = Asset.objects.create(
                owner_id=user_id,
                purpose=Asset.Purpose.ATTACHMENT,
                storage_key=key,
                mime_type="image/png",
                size_bytes=stat.size_bytes,
                sha256=stat.sha256,
                width=width,
                height=height,
                status=Asset.Status.ACTIVE,
            )
            target = {"topic": topic} if reply_id is None else {"reply": post}
            return AttachmentLink.objects.create(asset=asset, **target)
    except OperationalError:
        # A connection failure during commit can leave the outcome unknown.
        raise
    except Exception:
        discard_uncommitted_object(storage, key)
        raise
