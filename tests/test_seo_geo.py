"""Tests for V4 SEO, GEO (/llms.txt, /llms-full.txt), JSON-LD, robots, and CSS guards."""

from __future__ import annotations

import json
import pathlib
import re

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Topic
from apps.discussions.services import publish_reply, publish_topic
from apps.economy.models import Wallet
from apps.nodes.models import Group, Node
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "seo-geo-correct-horse-921!"


def _create_user(username: str, email: str, *, superuser: bool = False) -> User:
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(username=username, email=email, password=PASSWORD)
    User.objects.filter(pk=user.pk).update(
        status=User.Status.ACTIVE, is_active=True, is_superuser=superuser
    )
    user.refresh_from_db()
    return user


def _enable_indexing(actor: User, settings) -> None:
    settings.ALLOW_ROBOTS_INDEXING = True
    call_command("set_robots_indexing", "allow", actor=actor.username, reason="SEO/GEO test")


def _extract_json_ld(html: str) -> list[dict]:
    blocks = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, flags=re.DOTALL
    )
    return [json.loads(block) for block in blocks]


def test_llms_geo_endpoints_and_sitemap_respect_indexing_and_privacy(settings):
    admin = _create_user("seoadmin", "seoadmin@example.test", superuser=True)
    member = _create_user("seomember", "seomember@example.test")
    Wallet.objects.update_or_create(user=member, defaults={"level": 1, "experience": 60})
    group = Group.objects.create(slug="seo-grp", name="SEO 板块")
    pub_node = Node.objects.create(group=group, slug="seo-pub", name="公开节点")
    hidden_node = Node.objects.create(
        group=group, slug="seo-hidden", name="隐藏节点", status=Node.Status.HIDDEN
    )

    pub_topic = publish_topic(
        node_id=pub_node.pk,
        author_id=member.pk,
        title="公开测评与优化笔记",
        body_md="PUBLIC_SEO_BODY_MARKER 详细测速数据与部署架构记录。",
        kind=Topic.Kind.BENCHMARK,
    )
    publish_reply(
        author_id=admin.pk,
        node_id=pub_node.pk,
        topic_id=pub_topic.pk,
        body_md="PUBLIC_REPLY_MARKER 实测延迟极低。",
    )
    login_gated = publish_topic(
        node_id=pub_node.pk,
        author_id=member.pk,
        title="仅登录可见私密讨论",
        body_md="PRIVATE_LOGIN_SECRET_MARKER",
        read_permission=Topic.ReadPermission.LOGIN,
    )
    reply_gated = publish_topic(
        node_id=pub_node.pk,
        author_id=member.pk,
        title="回复可见内部参数",
        body_md="PRIVATE_REPLY_SECRET_MARKER",
        read_permission=Topic.ReadPermission.REPLY,
    )
    hidden_topic = Topic.objects.create(
        node=hidden_node,
        author=admin,
        title="隐藏节点内部主题",
        body_md="HIDDEN_NODE_SECRET_MARKER",
    )

    anon = Client()
    # Closed indexing by default -> /llms.txt and /llms-full.txt return 404.
    assert anon.get(reverse("llms-txt")).status_code == 404
    assert anon.get(reverse("llms-full-txt")).status_code == 404

    # Enable indexing cleanly.
    _enable_indexing(admin, settings)

    llms_resp = anon.get(reverse("llms-txt"))
    assert llms_resp.status_code == 200
    assert llms_resp["Content-Type"].startswith("text/markdown")
    assert "X-Robots-Tag" not in llms_resp
    assert 'rel="alternate" type="text/plain" title="LLMs Context"' in anon.get(
        reverse("home")
    ).content.decode("utf-8")
    llms_body = llms_resp.content.decode("utf-8")
    assert pub_topic.title in llms_body
    assert f"/t/{pub_topic.pk}" in llms_body
    assert login_gated.title not in llms_body
    assert reply_gated.title not in llms_body
    assert hidden_topic.title not in llms_body
    assert "PRIVATE_LOGIN_SECRET_MARKER" not in llms_body

    llms_full_resp = anon.get(reverse("llms-full-txt"))
    assert llms_full_resp.status_code == 200
    assert llms_full_resp["Content-Type"].startswith("text/markdown")
    llms_full_body = llms_full_resp.content.decode("utf-8")
    assert "PUBLIC_SEO_BODY_MARKER" in llms_full_body
    assert "PUBLIC_REPLY_MARKER" in llms_full_body
    assert "PRIVATE_LOGIN_SECRET_MARKER" not in llms_full_body
    assert "PRIVATE_REPLY_SECRET_MARKER" not in llms_full_body
    assert "HIDDEN_NODE_SECRET_MARKER" not in llms_full_body

    # TopicSitemap must only emit PUBLIC topics and include <lastmod>.
    topic_sitemap = anon.get("/sitemap-topics.xml").content.decode("utf-8")
    assert f"/t/{pub_topic.pk}" in topic_sitemap
    assert "<lastmod>" in topic_sitemap
    assert f"/t/{login_gated.pk}" not in topic_sitemap
    assert f"/t/{reply_gated.pk}" not in topic_sitemap
    assert f"/t/{hidden_topic.pk}" not in topic_sitemap

    # robots.txt exposes GEO feeds and blocks noisy parameterized views.
    robots_body = anon.get(reverse("robots")).content.decode("utf-8")
    assert "Allow: /llms.txt" in robots_body
    assert "Allow: /llms-full.txt" in robots_body
    assert "Allow: /feed.xml" in robots_body
    assert "Disallow: /*?sort=" in robots_body


def test_jsonld_og_meta_crawl_budget_and_kind_resolution_filtering(settings):
    admin = _create_user("jsonadmin", "jsonadmin@example.test", superuser=True)
    member = _create_user("jsonmember", "jsonmember@example.test")
    Wallet.objects.update_or_create(user=member, defaults={"level": 1, "experience": 60})
    _enable_indexing(admin, settings)

    group = Group.objects.create(slug="j-grp", name="结构化数据")
    node = Node.objects.create(group=group, slug="j-node", name="测试节点")

    bench_topic = publish_topic(
        node_id=node.pk,
        author_id=member.pk,
        title="Tokyo YABS 基准",
        body_md="BENCHJSONLDMARKER",
        kind=Topic.Kind.BENCHMARK,
    )
    trade_topic = publish_topic(
        node_id=node.pk,
        author_id=member.pk,
        title="[出售] CN2 GIA 闲置机器",
        body_md="TRADE_BODY_MARKER",
        kind=Topic.Kind.TRADE_SELL,
    )
    gated_topic = publish_topic(
        node_id=node.pk,
        author_id=member.pk,
        title="回复可见评测密码",
        body_md="TOP_SECRET_BODY_MUST_NOT_LEAK_IN_JSONLD",
        read_permission=Topic.ReadPermission.REPLY,
    )

    anon = Client()
    home_resp = anon.get(reverse("home"))
    assert home_resp.status_code == 200
    assert "X-Robots-Tag" not in home_resp
    home_html = home_resp.content.decode("utf-8")
    assert 'property="og:type" content="website"' in home_html
    home_ld = _extract_json_ld(home_html)
    assert any(
        any(item.get("@type") == "WebSite" for item in block.get("@graph", []))
        for block in home_ld
    )

    # Filtered/sorted parameter duplicates get noindex, follow for crawl-budget hygiene.
    filtered_resp = anon.get(reverse("home") + "?filter=trade&sort=replies")
    assert filtered_resp.status_code == 200
    assert filtered_resp["X-Robots-Tag"] == "noindex, follow"

    # Topic detail JSON-LD: public topic carries text; gated topic MUST NOT leak text.
    bench_html = anon.get(reverse("topic-detail", args=[bench_topic.pk])).content.decode("utf-8")
    assert 'property="og:type" content="article"' in bench_html
    assert 'property="article:section"' in bench_html
    bench_ld = _extract_json_ld(bench_html)
    assert any(
        any(
            item.get("@type") == "DiscussionForumPosting"
            and "BENCHJSONLDMARKER" in item.get("text", "")
            for item in block.get("@graph", [])
        )
        for block in bench_ld
    )

    gated_html = anon.get(reverse("topic-detail", args=[gated_topic.pk])).content.decode("utf-8")
    assert "TOP_SECRET_BODY_MUST_NOT_LEAK_IN_JSONLD" not in gated_html

    # Author logged in: BENCHMARK hides resolution bar; TRADE_SELL renders bar + safety card.
    author_client = Client()
    author_client.force_login(member)
    bench_author_html = author_client.get(
        reverse("topic-detail", args=[bench_topic.pk])
    ).content.decode("utf-8")
    assert "resolution-bar" not in bench_author_html

    trade_author_html = author_client.get(
        reverse("topic-detail", args=[trade_topic.pk])
    ).content.decode("utf-8")
    assert "resolution-bar" in trade_author_html
    assert "trade-safety-card" in trade_author_html


def test_site_css_v4_static_design_invariants():
    css = pathlib.Path("apps/web/static/web/site.css").read_text(encoding="utf-8")
    # Zero green non-AA CTA and zero hover underline on topic title links.
    assert "#16a34a" not in css
    hover_blocks = re.findall(r"\.topic-title-link:hover\s*\{([^}]*)\}", css)
    assert hover_blocks, "Missing .topic-title-link:hover rule"
    for block in hover_blocks:
        assert "text-decoration: underline" not in block
    assert "text-decoration: none" in hover_blocks[0]

    # Unified 3-mode coverage for level tiers & readonly badge.
    assert "--tier-1-fg:" in css and "--tier-5-fg:" in css
    assert "--badge-readonly-fg: #fca5a5" in css
    assert css.count("--badge-readonly-fg: #fca5a5") == 2  # media dark + [data-theme="dark"]
