"""Tests for deterministic SVG cartoon avatars, unified login-code UI, role badges, RSS & hubs."""

from __future__ import annotations

import pathlib

import pytest
from django.contrib.staticfiles import finders
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Profile, User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Reply, Topic
from apps.discussions.services import publish_reply, publish_topic
from apps.economy.models import FreeFeed, Wallet
from apps.moderation.models import RoleGrant
from apps.moderation.services import control_topic
from apps.nodes.models import Group, Node
from apps.siteconfig.models import CommunityDirectoryItem, RegistrationPolicy, SiteAnnouncement

pytestmark = pytest.mark.django_db
PASSWORD = "hub-test-correct-horse-921!"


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


def test_svg_cartoon_avatar_endpoint_and_reroll():
    user = _create_user("avataruser", "avataruser@example.test")
    client = Client()

    resp0 = client.get(reverse("generated-avatar", args=[user.pk]) + "?s=0")
    assert resp0.status_code == 200
    assert resp0["Content-Type"].startswith("image/svg+xml")
    svg0 = resp0.content.decode("utf-8")
    assert "<svg" in svg0
    assert "<script" not in svg0.lower()

    resp1 = client.get(reverse("generated-avatar", args=[user.pk]) + "?s=777")
    assert resp1.status_code == 200
    assert resp1.content.decode("utf-8") != svg0

    client.force_login(user)
    reroll_resp = client.post(reverse("reroll-avatar"))
    assert reroll_resp.status_code == 302
    profile = Profile.objects.get(user=user)
    assert profile.avatar_seed >= 100_000


def test_unified_login_code_page_and_role_badges_and_author_only_filter():
    client = Client()
    otp_html = client.get(reverse("login-code")).content.decode("utf-8")
    assert otp_html.count('name="email"') == 1
    assert "获取验证码" in otp_html

    group = Group.objects.create(slug="hub-g", name="Hub")
    node = Node.objects.create(group=group, slug="hub-n", name="极客节点")
    admin_user = _create_user("hubadmin", "hubadmin@example.test", superuser=True)
    mod_user = _create_user("hubmod", "hubmod@example.test")
    RoleGrant.objects.create(
        user=mod_user, role="MODERATOR", scope_type="NODE", node=node, granted_by=admin_user
    )

    topic = publish_topic(
        node_id=node.pk,
        author_id=admin_user.pk,
        title="管理员发布的公开讨论",
        body_md="正文测试。",
    )
    publish_reply(
        author_id=mod_user.pk, node_id=node.pk, topic_id=topic.pk, body_md="版主回复内容"
    )
    publish_reply(
        author_id=admin_user.pk, node_id=node.pk, topic_id=topic.pk, body_md="楼主补充说明"
    )

    detail_html = client.get(reverse("topic-detail", args=[topic.pk])).content.decode("utf-8")
    assert "管理员" in detail_html
    assert "楼主" in detail_html
    assert "本版版主" in detail_html
    assert "版主回复内容" in detail_html

    author_only_html = client.get(
        reverse("topic-detail", args=[topic.pk]) + "?author_only=1"
    ).content.decode("utf-8")
    assert "楼主补充说明" in author_only_html
    assert "版主回复内容" not in author_only_html


def test_community_hub_routes_directory_and_rss_privacy():
    admin = _create_user("diradmin", "diradmin@example.test", superuser=True)
    member = _create_user("dirmember", "dirmember@example.test")
    Wallet.objects.update_or_create(user=member, defaults={"level": 1, "experience": 60})
    group = Group.objects.create(slug="rss-g", name="RSS")
    node = Node.objects.create(group=group, slug="rss-n", name="RSS节点")

    pub_topic = publish_topic(
        node_id=node.pk,
        author_id=admin.pk,
        title="公开 RSS 主题",
        body_md="PUBLIC_RSS_BODY_MARKER",
    )
    gated_topic = publish_topic(
        node_id=node.pk,
        author_id=member.pk,
        title="隐藏 RSS 受限主题",
        body_md="GATED_RSS_SECRET_MARKER",
        read_permission=Topic.ReadPermission.LOGIN,
    )
    control_topic(
        actor_id=admin.pk, topic_id=pub_topic.pk, action="PIN_TOPIC", reason="社区置顶示范"
    )

    c_admin = Client()
    c_admin.force_login(admin)
    c_admin.post(reverse("console:reauth"), {"password": PASSWORD})
    c_admin.post(
        reverse("manage-directory"),
        {
            "kind": CommunityDirectoryItem.Kind.FRIEND_LINK,
            "title": "ServerMonitor",
            "url": "https://example.org/monitor",
            "badge_text": "测速",
            "description": "全球三网监控站",
            "sort_order": 1,
        },
    )
    c_admin.post(
        reverse("manage-directory"),
        {
            "kind": CommunityDirectoryItem.Kind.PARTNER,
            "title": "ByteCloud VPS",
            "url": "https://example.org/cloud",
            "badge_text": "官方认证",
            "description": "优质 BGP 节点",
            "sort_order": 2,
        },
    )

    anon = Client()
    for url in (
        reverse("featured-topics"),
        reverse("moderation-log"),
        reverse("invites-hub"),
        reverse("partners-directory"),
        reverse("links-directory"),
        reverse("about"),
        reverse("privacy"),
        reverse("lottery-hub"),
    ):
        assert anon.get(url).status_code == 200, url

    assert "ServerMonitor" in anon.get(reverse("links-directory")).content.decode("utf-8")
    assert "ByteCloud VPS" in anon.get(reverse("partners-directory")).content.decode("utf-8")
    assert "社区置顶示范" in anon.get(reverse("moderation-log")).content.decode("utf-8")

    # Non-superuser cannot access directory management.
    c_member = Client()
    c_member.force_login(member)
    assert c_member.get(reverse("manage-directory")).status_code == 403

    # RSS must contain ONLY PUBLIC topics and NEVER leak LOGIN/REPLY/LEVEL gated topics.
    rss_xml = anon.get(reverse("rss-feed")).content.decode("utf-8")
    assert pub_topic.title in rss_xml
    assert gated_topic.title not in rss_xml
    assert "GATED_RSS_SECRET_MARKER" not in rss_xml


def test_v3_craft_announcements_icons_auth_clean_and_hot_reply():
    admin = _create_user("v3admin", "v3admin@example.test", superuser=True)
    member = _create_user("v3member", "v3member@example.test")
    group = Group.objects.create(slug="v3-grp", name="V3 综合")
    node = Node.objects.create(group=group, slug="v3-node", name="V3 节点")

    topic = publish_topic(
        node_id=node.pk,
        author_id=member.pk,
        title="Pinned locked craft check",
        body_md="Checking badge alignment and **HOT** reply highlight.",
    )
    control_topic(
        topic_id=topic.pk, actor_id=admin.pk, action="PIN_TOPIC", reason="Pin for craft check"
    )
    control_topic(
        topic_id=topic.pk,
        actor_id=admin.pk,
        action="LOCK_TOPIC",
        reason="Lock for read-only badge",
    )
    reply = Reply.objects.create(
        topic=topic,
        author=admin,
        floor_no=1,
        body_md="Most helpful diagnostic breakdown!",
    )
    FreeFeed.objects.create(
        giver=member,
        recipient=admin,
        target_kind=FreeFeed.TargetKind.REPLY,
        target_id=reply.pk,
        feed_date=timezone.localdate(),
    )

    # 1. Superuser announcement CRUD console + non-superuser 403
    c_member = Client()
    c_member.force_login(member)
    assert c_member.get(reverse("manage-announcements")).status_code == 403

    c_admin = Client()
    c_admin.force_login(admin)
    c_admin.post(reverse("console:reauth"), {"password": PASSWORD})
    resp_create = c_admin.post(
        reverse("manage-announcements"),
        {
            "title": "ByteMoot V3 Craft Release",
            "body_md": "Updated Lucide icons, frosted code fold, and announcement modal.",
            "level": SiteAnnouncement.Level.EVENT,
            "show_banner": "on",
            "show_modal": "on",
            "is_active": "on",
        },
        follow=True,
    )
    assert resp_create.status_code == 200
    ann = SiteAnnouncement.objects.get(title="ByteMoot V3 Craft Release")
    assert ann.version == 1

    # Bump version & toggle active round-trip
    c_admin.post(
        reverse("manage-announcements"),
        {"action": "bump", "announcement_id": str(ann.pk)},
    )
    ann.refresh_from_db()
    assert ann.version == 2

    # 2. Rendered signup page under OPEN mode MUST NOT contain theme toggle buttons
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    anon = Client()
    signup_resp = anon.get(reverse("signup"))
    assert signup_resp.status_code == 200
    assert "data-theme-toggle" not in signup_resp.content.decode("utf-8")

    # 3. CLOSED registration policy removes redundant signup buttons on guest home & auth pages
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})
    home_html = anon.get(reverse("home")).content.decode("utf-8")
    assert "announcement-bar" in home_html
    assert 'id="site-announcement-dialog"' in home_html
    assert "ByteMoot V3 Craft Release" in home_html
    assert "IP:" in home_html
    assert "footer-ip" in home_html
    assert "badge-readonly" in home_html
    assert "只读" in home_html
    assert "title-flag-pin" in home_html
    assert f'href="{reverse("signup")}"' not in home_html

    for url_name in ("login", "login-code", "recover-account"):
        auth_html = anon.get(reverse(url_name)).content.decode("utf-8")
        assert "data-theme-toggle" not in auth_html, url_name

    # 4. Vendored Lucide sprite exists via staticfiles finder with expected SVG symbols
    sprite_path = finders.find("web/icons.svg")
    assert sprite_path is not None
    sprite_svg = pathlib.Path(sprite_path).read_text(encoding="utf-8")
    assert 'id="i-pin"' in sprite_svg
    assert 'id="i-monitor"' in sprite_svg

    # 5. Topic detail renders HOT pinned reply card when reply has FreeFeed >= 1
    detail_html = anon.get(reverse("topic-detail", args=[topic.pk])).content.decode("utf-8")
    assert "is-hot-reply" in detail_html
    assert "badge-hot-ribbon" in detail_html
    assert "HOT" in detail_html

