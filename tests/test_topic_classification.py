"""Regression tests for ADR-025 topic kind/resolution_status, feed filtering, and SQL limits."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Topic
from apps.discussions.services import edit_post, publish_topic, update_topic_resolution
from apps.economy.models import Wallet
from apps.moderation.services import set_node_moderator
from apps.nodes.models import Group, Node
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "classification-test-horse-921!"


def _create_user(username: str, email: str, *, level: int = 1) -> User:
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(
        username=username, email=email, password=PASSWORD
    )
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    Wallet.objects.update_or_create(pk=user.pk, defaults={"level": level, "experience": level * 60})
    user.refresh_from_db()
    return user


def test_topic_kind_and_resolution_validation_and_persistence():
    group = Group.objects.create(slug="vps", name="VPS")
    node = Node.objects.create(group=group, slug="trade", name="交易")
    author = _create_user("trader1", "trader1@example.test")

    with pytest.raises(ValidationError):
        publish_topic(
            author_id=author.pk,
            node_id=node.pk,
            title="Bad kind",
            body_md="Body",
            kind="INVALID_KIND",
        )

    with pytest.raises(ValidationError):
        publish_topic(
            author_id=author.pk,
            node_id=node.pk,
            title="Bad status",
            body_md="Body",
            resolution_status="INVALID_STATUS",
        )

    topic = publish_topic(
        author_id=author.pk,
        node_id=node.pk,
        title="出闲置东京小鸡",
        body_md="配置 1C1G",
        kind=Topic.Kind.TRADE_SELL,
        resolution_status=Topic.ResolutionStatus.IN_PROGRESS,
    )
    assert topic.kind == Topic.Kind.TRADE_SELL
    assert topic.resolution_status == Topic.ResolutionStatus.IN_PROGRESS

    edited = edit_post(
        author_id=author.pk,
        topic_id=topic.pk,
        node_id=node.pk,
        version=topic.version,
        title="出闲置东京小鸡（已刀）",
        body_md="配置 1C1G，包 push",
        kind=Topic.Kind.TRADE_GROUP,
        resolution_status=Topic.ResolutionStatus.COMPLETED,
    )
    assert edited.kind == Topic.Kind.TRADE_GROUP
    assert edited.resolution_status == Topic.ResolutionStatus.COMPLETED


def test_update_topic_resolution_permissions_and_locked_guard():
    group = Group.objects.create(slug="tech-g", name="技术")
    node = Node.objects.create(group=group, slug="help", name="求助")
    hidden_node = Node.objects.create(
        group=group, slug="secret", name="隐藏", status=Node.Status.HIDDEN
    )
    author = _create_user("alice_t", "alice_t@example.test")
    other = _create_user("bob_t", "bob_t@example.test")
    admin = _create_user("admin_t", "admin_t@example.test")
    User.objects.filter(pk=admin.pk).update(is_superuser=True)
    mod = _create_user("mod_t", "mod_t@example.test")
    set_node_moderator(actor_id=admin.pk, user_id=mod.pk, node_id=node.pk, enabled=True)

    topic = publish_topic(
        author_id=author.pk,
        node_id=node.pk,
        title="Nginx 反代 WS 报错",
        body_md="```bash\ncurl -I http://127.0.0.1\n```",
        kind=Topic.Kind.HELP,
    )
    # Simulate topic created past the 1-hour content edit window: author can still mark solved.
    Topic.objects.filter(pk=topic.pk).update(created_at=timezone.now() - timedelta(hours=5))

    client = Client()
    url = reverse("update-topic-resolution", args=[topic.pk])
    assert client.post(url, {"resolution_status": Topic.ResolutionStatus.SOLVED}).status_code == 302

    client.force_login(other)
    with patch("apps.web.views._auth_budget", return_value=True):
        assert (
            client.post(url, {"resolution_status": Topic.ResolutionStatus.SOLVED}).status_code
            == 403
        )

    client.force_login(author)
    with patch("apps.web.views._auth_budget", return_value=True):
        resp = client.post(url, {"resolution_status": Topic.ResolutionStatus.SOLVED})
    assert resp.status_code == 302
    assert resp.url == reverse("topic-detail", args=[topic.pk])
    topic.refresh_from_db()
    assert topic.resolution_status == Topic.ResolutionStatus.SOLVED

    # Node moderator can also update status, unless topic is locked.
    updated = update_topic_resolution(
        actor_id=mod.pk,
        topic_id=topic.pk,
        resolution_status=Topic.ResolutionStatus.OPEN,
        can_moderate=True,
    )
    assert updated.resolution_status == Topic.ResolutionStatus.OPEN

    Topic.objects.filter(pk=topic.pk).update(is_locked=True)
    with pytest.raises(PermissionDenied):
        update_topic_resolution(
            actor_id=author.pk,
            topic_id=topic.pk,
            resolution_status=Topic.ResolutionStatus.COMPLETED,
        )

    hidden_topic = Topic.objects.create(
        node=hidden_node,
        author=author,
        title="Hidden",
        body_md="Hidden body",
        kind=Topic.Kind.TRADE_SELL,
    )
    with pytest.raises(PermissionDenied):
        update_topic_resolution(
            actor_id=author.pk,
            topic_id=hidden_topic.pk,
            resolution_status=Topic.ResolutionStatus.COMPLETED,
        )


def test_feed_filter_sort_hide_done_and_sql_ceilings():
    group = Group.objects.create(slug="community", name="社区")
    node = Node.objects.create(group=group, slug="bench", name="测评")
    hidden_node = Node.objects.create(
        group=group, slug="hidden-node", name="隐藏", status=Node.Status.HIDDEN
    )
    author = _create_user("feeduser", "feeduser@example.test")

    t_sell_open = publish_topic(
        author_id=author.pk,
        node_id=node.pk,
        title="[出售] 美西 CN2 GIA",
        body_md="1C1G 年付",
        kind=Topic.Kind.TRADE_SELL,
        resolution_status=Topic.ResolutionStatus.OPEN,
    )
    t_sell_done = publish_topic(
        author_id=author.pk,
        node_id=node.pk,
        title="[已成交] 新加坡轻量",
        body_md="已出",
        kind=Topic.Kind.TRADE_SELL,
        resolution_status=Topic.ResolutionStatus.COMPLETED,
    )
    t_bench = publish_topic(
        author_id=author.pk,
        node_id=node.pk,
        title="YABS 跑分基准",
        body_md="Geekbench 6",
        kind=Topic.Kind.BENCHMARK,
        resolution_status=Topic.ResolutionStatus.OPEN,
    )
    Topic.objects.filter(pk=t_bench.pk).update(reply_count=42)
    Topic.objects.create(
        node=hidden_node,
        author=author,
        title="Secret Trade",
        body_md="Should never leak",
        kind=Topic.Kind.TRADE_SELL,
    )

    client = Client()
    trade_resp = client.get(reverse("home"), {"filter": "trade"})
    assert trade_resp.status_code == 200
    trade_ids = [t.pk for t in trade_resp.context["page"]]
    assert set(trade_ids) == {t_sell_open.pk, t_sell_done.pk}
    # Canonical URL stays clean on filtered views.
    assert trade_resp.context["canonical_url"].endswith("/")

    active_trade_resp = client.get(reverse("home"), {"filter": "trade", "hide_done": "1"})
    assert [t.pk for t in active_trade_resp.context["page"]] == [t_sell_open.pk]

    sorted_resp = client.get(reverse("home"), {"sort": "replies"})
    assert sorted_resp.context["page"][0].pk == t_bench.pk

    # Invalid filter/sort values fall back safely instead of failing.
    fallback_resp = client.get(reverse("node-detail", args=[node.slug]), {
        "filter": "bogus",
        "sort": "bogus",
    })
    assert fallback_resp.status_code == 200
    assert fallback_resp.context["active_filter"] == "all"
    assert fallback_resp.context["active_sort"] == "active"

    # SQL budget guard on filtered home & node_detail.
    for url, limit in (
        (reverse("home") + "?filter=trade&sort=replies&hide_done=1", 6),
        (reverse("node-detail", args=[node.slug]) + "?filter=tech&sort=newest", 6),
    ):
        with CaptureQueriesContext(connection) as ctx:
            resp = client.get(url)
        assert resp.status_code == 200
        assert len(ctx.captured_queries) <= limit, (
            f"{url} ran {len(ctx.captured_queries)} queries (limit {limit})"
        )
