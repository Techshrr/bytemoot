from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse
from redis.exceptions import RedisError

from apps.accounts.models import User
from apps.discussions.models import Topic
from apps.discussions.services import edit_post, publish_reply, publish_topic
from apps.interactions.models import Bookmark, NodeFollow, TopicFollow
from apps.moderation.services import set_node_moderator
from apps.nodes.models import Group, Node
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db
PASSWORD = "local-test-correct-horse-731!"


def _member(username, email):
    user = User(
        username=username, email=email, created_via=User.Origin.EMAIL,
        status=User.Status.ACTIVE, is_active=True,
    )
    user.set_password(PASSWORD)
    user.save()
    return user


def _csrf_token(client, url="/"):
    client.get(url)
    return client.cookies["csrftoken"].value


def test_ui_011_htmx_posts_require_csrf_and_enforce_object_authorization():
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    hidden_node = Node.objects.create(
        group=group, slug="secret", name="Secret", status=Node.Status.HIDDEN,
    )
    owner = User.objects.create_superuser("owner", "owner@example.test", PASSWORD)
    other = _member("other", "other@example.test")
    topic = publish_topic(author_id=owner.pk, node_id=node.pk, title="Public", body_md="Body")
    hidden_topic = Topic.objects.create(
        node=node, author=owner, title="Hidden", body_md="Secret body", status=Topic.Status.HIDDEN,
    )
    reply = publish_reply(author_id=owner.pk, node_id=node.pk, topic_id=topic.pk, body_md="Reply")
    item = Notification.objects.create(
        recipient=owner, kind="REPLY_TO_TOPIC", topic=topic, reply=reply,
        idempotency_key=f"ui-011:{owner.pk}:{reply.pk}",
    )

    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(other)
    hx = {"HTTP_HX_REQUEST": "true"}

    # Missing CSRF token MUST be rejected with 403 on every HTMX POST mutation.
    for url, payload in (
        (reverse("bookmark-topic", args=[topic.pk]), {"action": "save"}),
        (reverse("follow-topic", args=[topic.pk]), {"action": "follow"}),
        (reverse("follow-node", args=[node.slug]), {"action": "follow"}),
        (reverse("read-notification", args=[item.pk]), {}),
        (reverse("markdown-preview"), {"body_md": "**hi**"}),
    ):
        response = csrf_client.post(url, payload, **hx)
        assert response.status_code == 403

    token = _csrf_token(csrf_client)
    hx_csrf = {"HTTP_HX_REQUEST": "true", "HTTP_X_CSRFTOKEN": token}

    # With valid CSRF, object-level authorization still blocks cross-user/hidden access.
    assert csrf_client.post(
        reverse("read-notification", args=[item.pk]), {}, **hx_csrf,
    ).status_code == 404
    item.refresh_from_db()
    assert item.read_at is None

    assert csrf_client.post(
        reverse("bookmark-topic", args=[hidden_topic.pk]), {"action": "save"}, **hx_csrf,
    ).status_code == 404
    assert csrf_client.post(
        reverse("follow-topic", args=[hidden_topic.pk]), {"action": "follow"}, **hx_csrf,
    ).status_code == 404
    assert csrf_client.post(
        reverse("follow-node", args=[hidden_node.slug]), {"action": "follow"}, **hx_csrf,
    ).status_code == 404
    assert not Bookmark.objects.exists()
    assert not TopicFollow.objects.exists()
    assert not NodeFollow.objects.exists()


def test_ui_012_and_ui_013_htmx_fragments_cache_isolation_and_no_js_fallback(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    owner = User.objects.create_superuser("owner", "owner@example.test", PASSWORD)
    topic = publish_topic(
        author_id=owner.pk, node_id=node.pk, title="Secret owner topic", body_md="B",
    )
    reply = publish_reply(author_id=owner.pk, node_id=node.pk, topic_id=topic.pk, body_md="Reply")
    item = Notification.objects.create(
        recipient=owner, kind="REPLY_TO_TOPIC", topic=topic, reply=reply,
        idempotency_key=f"ui-011:{owner.pk}:{reply.pk}",
    )

    # Unauthenticated HTMX POST returns 401 + HX-Redirect, private/no-store, and no leaked content.
    anon_hx = client.post(
        reverse("read-notification", args=[item.pk]), {}, HTTP_HX_REQUEST="true",
    )
    assert anon_hx.status_code == 401
    assert anon_hx["HX-Redirect"] == reverse("login")
    assert "private" in anon_hx["Cache-Control"] and "no-store" in anon_hx["Cache-Control"]
    assert "HX-Request" in anon_hx["Vary"] and "Cookie" in anon_hx["Vary"]
    assert b"Secret owner topic" not in anon_hx.content

    # Authenticated HTMX fragment updates state and sets strict private/no-store + Vary headers.
    client.force_login(owner)
    bm_url = reverse("bookmark-topic", args=[topic.pk])
    saved = client.post(bm_url, {"action": "save"}, HTTP_HX_REQUEST="true")
    assert saved.status_code == 200
    assert "private" in saved["Cache-Control"] and "no-store" in saved["Cache-Control"]
    assert "HX-Request" in saved["Vary"] and "Cookie" in saved["Vary"]
    assert "取消收藏" in saved.content.decode()
    assert Bookmark.objects.filter(user=owner, topic=topic).exists()

    removed = client.post(bm_url, {"action": "remove"}, HTTP_HX_REQUEST="true")
    assert removed.status_code == 200
    assert "收藏主题" in removed.content.decode()
    assert not Bookmark.objects.exists()

    notif_hx = client.post(
        reverse("read-notification", args=[item.pk]), {}, HTTP_HX_REQUEST="true",
    )
    assert notif_hx.status_code == 200
    assert "private" in notif_hx["Cache-Control"] and "no-store" in notif_hx["Cache-Control"]
    assert "已读" in notif_hx.content.decode()
    item.refresh_from_db()
    assert item.read_at is not None

    # No-JS fallback: ordinary form POST (no HX-Request header) redirects cleanly.
    no_js = client.post(bm_url, {"action": "save"})
    assert no_js.status_code == 302
    assert no_js.url == reverse("topic-detail", args=[topic.pk])


def test_revision_history_enforces_author_moderator_and_hidden_visibility(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    other_node = Node.objects.create(group=group, slug="rust", name="Rust")
    author = _member("author", "author@example.test")
    bystander = _member("bystander", "bystander@example.test")
    node_mod = _member("nodemod", "nodemod@example.test")
    other_mod = _member("othermod", "othermod@example.test")
    admin = User.objects.create_superuser("admin", "admin@example.test", PASSWORD)
    set_node_moderator(actor_id=admin.pk, user_id=node_mod.pk, node_id=node.pk, enabled=True)
    set_node_moderator(actor_id=admin.pk, user_id=other_mod.pk, node_id=other_node.pk, enabled=True)

    topic = publish_topic(author_id=author.pk, node_id=node.pk, title="V1", body_md="Initial body")
    edit_post(
        author_id=author.pk, node_id=node.pk, topic_id=topic.pk, version=1,
        title="V2", body_md="Edited body", reason="Fix typo",
    )
    url = reverse("topic-revisions", args=[topic.pk])

    # Anonymous redirects to login.
    assert client.get(url).status_code == 302

    # Bystander and out-of-scope moderator denied.
    client.force_login(bystander)
    assert client.get(url).status_code == 403
    client.force_login(other_mod)
    assert client.get(url).status_code == 403

    # Author can view both versions while published, with noindex & no-store.
    client.force_login(author)
    resp = client.get(url)
    assert resp.status_code == 200
    assert "noindex" in resp["X-Robots-Tag"]
    assert "no-store" in resp["Cache-Control"]
    assert b"Initial body" in resp.content and b"Edited body" in resp.content

    # Once hidden by moderation, ordinary author and other-node mod get 404; scoped mod gets 200.
    Topic.objects.filter(pk=topic.pk).update(status=Topic.Status.HIDDEN)
    assert client.get(url).status_code == 404
    client.force_login(other_mod)
    assert client.get(url).status_code == 404
    client.force_login(node_mod)
    mod_resp = client.get(url)
    assert mod_resp.status_code == 200
    assert b"Initial body" in mod_resp.content


def test_markdown_preview_uses_sanitizer_and_rate_limits_fail_closed(client):
    user = _member("writer", "writer@example.test")
    url = reverse("markdown-preview")
    assert client.post(url, {"body_md": "hi"}, HTTP_HX_REQUEST="true").status_code == 401

    client.force_login(user)
    with patch("apps.web.views._request_budget", return_value=True):
        resp = client.post(
            url,
            {"body_md": "**Bold** <script>alert(1)</script> [bad](javascript:alert(1))"},
            HTTP_HX_REQUEST="true",
        )
    assert resp.status_code == 200
    assert "private" in resp["Cache-Control"] and "no-store" in resp["Cache-Control"]
    assert b"<strong>Bold</strong>" in resp.content
    assert b"<script>" not in resp.content
    assert b"<a " not in resp.content and b"href=" not in resp.content

    with patch("apps.web.views._request_budget", return_value=False):
        limited = client.post(url, {"body_md": "hi"}, HTTP_HX_REQUEST="true")
    assert limited.status_code == 429 and limited["Retry-After"] == "60"

    with patch("apps.web.views._request_budget", side_effect=RedisError("down")):
        outage = client.post(url, {"body_md": "hi"}, HTTP_HX_REQUEST="true")
    assert outage.status_code == 503


def test_reply_quote_hides_author_when_cited_reply_is_hidden(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    author = _member("quotedauthor", "qa@example.test")
    replier = _member("replier", "rep@example.test")
    topic = publish_topic(author_id=replier.pk, node_id=node.pk, title="Quote test", body_md="Body")
    first = publish_reply(
        author_id=author.pk, node_id=node.pk, topic_id=topic.pk, body_md="First reply",
    )
    publish_reply(
        author_id=replier.pk, node_id=node.pk, topic_id=topic.pk,
        body_md="Second reply", reply_to_id=first.pk,
    )
    url = reverse("topic-detail", args=[topic.pk])
    visible = client.get(url).content.decode()
    assert "#1 楼" in visible and "quotedauthor" in visible

    first.status = Topic.Status.HIDDEN
    first.save(update_fields=["status"])
    after_hide = client.get(url).content.decode()
    assert "原回复已不可见" in after_hide
    assert "quotedauthor" not in after_hide
    assert "First reply" not in after_hide
