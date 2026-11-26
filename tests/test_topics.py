from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

import pytest
from django.db import IntegrityError, connection, connections
from django.utils import timezone

from apps.accounts.models import User
from apps.discussions.models import Topic, TopicRevision
from apps.discussions.services import publish_reply
from apps.nodes.models import Group, Node
from apps.notifications.models import OutboxEvent


@pytest.mark.django_db
def test_home_feed_limits_to_public_topics_and_paginates(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    hidden = Node.objects.create(group=group, slug="internal", name="Internal", status="HIDDEN")
    author = User.objects.create_superuser("author", "author@example.com", "test-password!")
    Topic.objects.bulk_create([
        Topic(node=node, author=author, title=f"Topic {i}", body_md="Body")
        for i in range(31)
    ])
    pinned = Topic.objects.create(
        node=node, author=author, title="Pinned", body_md="Body",
        is_pinned=True, last_activity_at=timezone.now(),
    )
    Topic.objects.create(node=hidden, author=author, title="Hidden", body_md="Body")
    first = list(client.get("/").context["page"])
    second = list(client.get("/", {"page": 2}).context["page"])
    assert first[0] == pinned
    assert len(first) == 30 and len(second) == 2
    assert not set(first).intersection(second)
    assert all(topic.node_id == node.pk for topic in first + second)


@pytest.mark.django_db
def test_topic_publish_read_and_visibility(client):
    group = Group.objects.create(slug="tech", name="技术")
    node = Node.objects.create(group=group, slug="python", name="Python")
    author = User.objects.create_superuser("author", "author@example.com", "test-password!")
    data = {"title": "分享笔记", "body_md": "<strong>正文</strong>"}
    url = "/nodes/python/new/"
    assert client.post(url, data).status_code == 302
    assert not Topic.objects.exists()
    client.force_login(author)
    with patch("apps.web.views._auth_budget", return_value=True):
        response = client.post(url, data)
    topic = Topic.objects.get()
    assert response.url == f"/topics/{topic.pk}/"
    assert b"&lt;strong&gt;" in client.get(response.url).content
    node.status = Node.Status.READ_ONLY
    node.save()
    assert client.post(url, data).status_code == 403
    assert client.get(response.url).status_code == 200
    group.status = Group.Status.HIDDEN
    group.save()
    assert client.get(response.url).status_code == 404


@pytest.mark.django_db(transaction=True)
def test_concurrent_replies_allocate_distinct_floors_and_update_count():
    count = 100
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    authors = [
        User.objects.create_superuser(f"author{i}", f"author{i}@example.com", "test-password!")
        for i in range(count)
    ]
    topic = Topic.objects.create(node=node, author=authors[0], title="Topic", body_md="Body")
    barrier = Barrier(count, timeout=45)

    def post(author):
        try:
            connection.ensure_connection()
            barrier.wait()
            return publish_reply(
                author_id=author.pk,
                node_id=node.pk,
                topic_id=topic.pk,
                body_md="Reply",
            ).floor_no
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=count) as pool:
        assert sorted(pool.map(post, authors)) == list(range(1, count + 1))
    topic.refresh_from_db()
    assert (topic.reply_count, topic.next_floor_no) == (count, count + 1)
    assert set(
        OutboxEvent.objects.filter(event_type="discussion.reply_created.v1")
        .values_list("aggregate_id", flat=True)
    ) == set(topic.replies.values_list("pk", flat=True))


@pytest.mark.django_db
def test_reply_and_counters_roll_back_when_outbox_write_fails():
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    author = User.objects.create_superuser("author", "author@example.test", "test-password!")
    topic = Topic.objects.create(node=node, author=author, title="Topic", body_md="Body")
    initial_activity = topic.last_activity_at
    with (
        patch("apps.discussions.services.OutboxEvent.objects.create", side_effect=IntegrityError),
        pytest.raises(IntegrityError),
    ):
        publish_reply(author_id=author.pk, node_id=node.pk, topic_id=topic.pk, body_md="Reply")
    topic.refresh_from_db()
    assert (topic.reply_count, topic.next_floor_no) == (0, 1)
    assert topic.last_activity_at == initial_activity
    assert not topic.replies.exists()
    assert not OutboxEvent.objects.exists()


@pytest.mark.django_db
def test_topic_edit_preserves_revision_and_rejects_stale_submission(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    author = User.objects.create_superuser("author", "author@example.com", "test-password!")
    other = User.objects.create_superuser("other", "other@example.com", "test-password!")
    topic = Topic.objects.create(node=node, author=author, title="Old title", body_md="Old body")
    detail = f"/topics/{topic.pk}/"
    url = detail + "edit/"
    assert b"<p>Old body</p>" in client.get(detail).content
    data = {"version": 1, "title": "New title", "body_md": "New body", "reason": "Correction"}
    client.force_login(other)
    assert client.post(url, data).status_code == 403
    client.force_login(author)
    assert client.post(url, data).status_code == 302
    edited = client.get(detail)
    assert b"<p>New body</p>" in edited.content
    assert b"Old body" not in edited.content
    assert client.post(url, {**data, "title": "Stale title"}).status_code == 409
    topic.refresh_from_db()
    assert (topic.version, topic.title) == (2, "New title")
    assert list(
        TopicRevision.objects.filter(topic=topic)
        .order_by("version")
        .values_list("body_md", flat=True)
    ) == ["Old body", "New body"]
    deletion = {"action": "delete", "confirm_delete": "yes", "version": 1}
    assert client.post(url, deletion).status_code == 409
    assert client.post(url, {**deletion, "version": 2}).status_code == 302
    deleted = client.get(detail)
    assert deleted.status_code == 404
    assert b"Old body" not in deleted.content and b"New body" not in deleted.content
    topic.refresh_from_db()
    assert topic.status == Topic.Status.DELETED
    assert TopicRevision.objects.filter(topic=topic).count() == 2
