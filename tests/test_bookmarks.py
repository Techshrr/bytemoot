import pytest
from django.urls import reverse

from apps.accounts.models import User
from apps.discussions.models import Topic
from apps.interactions.models import Bookmark, TopicFollow
from apps.nodes.models import Group, Node


@pytest.mark.django_db
def test_bookmarks_are_private_idempotent_and_respect_visibility(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    owner = User.objects.create_superuser("owner", "owner@example.com", "test-password!")
    other = User.objects.create_superuser("other", "other@example.com", "test-password!")
    topic = Topic.objects.create(node=node, author=owner, title="Saved topic", body_md="Body")
    action = reverse("bookmark-topic", args=[topic.pk])
    page = reverse("bookmarks")
    client.force_login(owner)
    for _ in range(2):
        assert client.post(action, {"action": "save"}).status_code == 302
    assert Bookmark.objects.count() == 1
    assert b"Saved topic" in client.get(page).content
    client.force_login(other)
    assert b"Saved topic" not in client.get(page).content
    client.post(action, {"action": "remove"})
    assert Bookmark.objects.count() == 1
    client.force_login(owner)
    Topic.objects.filter(pk=topic.pk).update(status=Topic.Status.HIDDEN)
    assert b"Saved topic" not in client.get(page).content
    assert client.post(action, {"action": "save"}).status_code == 404
    assert client.post(action, {"action": "remove"}).status_code == 302
    assert not Bookmark.objects.exists()


@pytest.mark.django_db
def test_topic_follow_is_idempotent_and_independent_of_bookmarks(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    user = User.objects.create_superuser("owner", "owner@example.com", "test-password!")
    topic = Topic.objects.create(node=node, author=user, title="Topic", body_md="Body")
    url = reverse("follow-topic", args=[topic.pk])
    assert client.post(url, {"action": "follow"}).status_code == 302
    assert not TopicFollow.objects.exists()
    client.force_login(user)
    for _ in range(2):
        assert client.post(url, {"action": "follow"}).status_code == 302
    assert TopicFollow.objects.get().user_id == user.pk
    assert not Bookmark.objects.exists()
    Topic.objects.filter(pk=topic.pk).update(status=Topic.Status.HIDDEN)
    assert client.post(url, {"action": "follow"}).status_code == 404
    assert client.post(url, {"action": "unfollow"}).status_code == 302
    assert not TopicFollow.objects.exists()
