from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.db import DatabaseError
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.discussions.models import Topic
from apps.discussions.services import publish_reply
from apps.interactions.services import set_topic_followed
from apps.nodes.models import Group, Node
from apps.notifications.inbox import process_next_reply
from apps.notifications.models import Notification, OutboxEvent
from apps.notifications.retry import MAX_ATTEMPTS


@pytest.mark.django_db
def test_reply_worker_defers_a_failed_event_without_stalling_the_queue():
    common = {"event_type": "discussion.reply_created.v1", "aggregate_type": "reply"}
    failed = OutboxEvent.objects.create(
        **common, aggregate_id=1, idempotency_key="older", attempts=MAX_ATTEMPTS - 2,
    )
    next_event = OutboxEvent.objects.create(**common, aggregate_id=2, idempotency_key="newer")
    with patch("apps.notifications.inbox.Reply.objects.filter", side_effect=DatabaseError):
        assert process_next_reply()
    failed.refresh_from_db()
    assert failed.status == OutboxEvent.Status.PENDING
    assert failed.next_attempt_at > timezone.now()
    assert process_next_reply()
    next_event.refresh_from_db()
    assert next_event.status == OutboxEvent.Status.DONE
    OutboxEvent.objects.filter(pk=failed.pk).update(next_attempt_at=timezone.now())
    with patch("apps.notifications.inbox.Reply.objects.filter", side_effect=DatabaseError):
        assert process_next_reply()
    failed.refresh_from_db()
    assert failed.status == OutboxEvent.Status.FAILED
    assert failed.attempts == MAX_ATTEMPTS


@pytest.mark.django_db(transaction=True)
def test_reply_worker_inbox_is_private_idempotent_and_filters_hidden_content(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    reader = User.objects.create_superuser("reader", "reader@example.com", "test-password!")
    author = User.objects.create_superuser("author", "author@example.com", "test-password!")
    topic = Topic.objects.create(node=node, author=reader, title="Followed topic", body_md="Body")
    for user in (reader, author):
        set_topic_followed(user_id=user.pk, topic_id=topic.pk, followed=True)
    reply = publish_reply(author_id=author.pk, node_id=node.pk, topic_id=topic.pk, body_md="Reply")
    call_command("run_notification_worker", once=True)
    OutboxEvent.objects.filter(event_type="discussion.reply_created.v1").update(status="PENDING")
    call_command("run_notification_worker", once=True)
    item = Notification.objects.get()
    assert (item.recipient_id, item.reply_id) == (reader.pk, reply.pk)
    inbox = reverse("notifications")
    mark = reverse("read-notification", args=[item.pk])
    client.force_login(author)
    assert b"Followed topic" not in client.get(inbox).content
    assert client.post(mark).status_code == 404
    client.force_login(reader)
    assert b"Followed topic" in client.get(inbox).content
    assert client.post(mark).status_code == 302
    item.refresh_from_db()
    assert item.read_at
    topic.replies.update(status=Topic.Status.HIDDEN)
    assert b"Followed topic" not in client.get(inbox).content
