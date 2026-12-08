"""Automated UX Content Audit tests for all 20 /console/* routes (docs/33)."""

from __future__ import annotations

import html
import re

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Reply, Topic
from apps.economy.models import LedgerEntry
from apps.escrow.models import EscrowOrder
from apps.invitations.models import Invitation
from apps.lotteries.models import Lottery
from apps.media.models import Asset
from apps.moderation.models import Report
from apps.nodes.models import Group, Node
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import (
    CommunityDirectoryItem,
    IntegrationConfig,
    RegistrationPolicy,
    SiteAnnouncement,
    SiteSettings,
)

pytestmark = pytest.mark.django_db
PASSWORD = "ux-copy-audit-password-921!"

BANNED_VISIBLE_TERMS = (
    "ADR-",
    "SecretProvider",
    "UNSET",
    "DEPLOY",
    "DEFAULT",
    "DISABLED",
    "CONFIG_PRESENT",
    "ENDPOINT_REACHABLE",
    "CREDENTIAL_VERIFIED",
    "FUNCTIONAL_VERIFIED",
    "STATE_MISCONFIGURED",
    "ChangeLog",
    "LedgerEntry",
    "Outbox",
    "Siteverify",
    "Django ORM",
    "Runtime Config",
    "DJANGO_SECRET_KEY",
    "DB_PASSWORD",
    "REDIS_PASSWORD",
    "TURNSTILE_SECRET_KEY",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "GITHUB_OAUTH_CLIENT_SECRET",
    "SMTP_PASSWORD",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "DJANGO_ALLOW_ROBOTS_INDEXING",
    "BYTEMOOT_ESCROW_CUSTODY_ENABLED",
    "SOCIALACCOUNT_AUTO_SIGNUP",
    "escrow_policy_version",
    "moderation.services",
    "admin_adjust_wallet",
    "PostgreSQL",
    "Redis",
    "Docker",
    "Webhook",
    "PITR",
)

BANNED_VISIBLE_REGEXES = (
    re.compile(r"\bS0\b"),
    re.compile(r"\bCAS\b"),
    re.compile(r"\bEpoch\b", re.IGNORECASE),
    re.compile(r"\bSecret\b", re.IGNORECASE),
    re.compile(r"\bMigration\b", re.IGNORECASE),
)


def _extract_visible_text(raw_html: str) -> str:
    cleaned = re.sub(
        r'<details class="c-tech-details">.*?</details>',
        " ",
        raw_html,
        flags=re.DOTALL,
    )
    cleaned = re.sub(r"<(script|style|head)[^>]*>.*?</\1>", " ", cleaned, flags=re.DOTALL | re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return html.unescape(re.sub(r"\s+", " ", cleaned)).strip()


def _create_member(username: str, email: str) -> User:
    pol, _ = RegistrationPolicy.objects.get_or_create(pk=1)
    prev_mode, prev_flag = pol.mode, pol.email_signup_enabled
    RegistrationPolicy.objects.filter(pk=1).update(mode="OPEN", email_signup_enabled=True)
    try:
        u = RegistrationService.register_email(username=username, email=email, password=PASSWORD)
    finally:
        RegistrationPolicy.objects.filter(pk=1).update(
            mode=prev_mode, email_signup_enabled=prev_flag
        )
    User.objects.filter(pk=u.pk).update(status=User.Status.ACTIVE, is_active=True)
    u.refresh_from_db()
    return u


def test_all_console_pages_use_unified_chinese_copy_and_hide_engineering_jargon():
    SiteSettings.objects.get_or_create(pk=1)
    RegistrationPolicy.objects.get_or_create(pk=1)
    IntegrationConfig.objects.get_or_create(pk=1)

    su = User.objects.create_superuser(
        username="uxauditadmin", email="uxauditadmin@example.test", password=PASSWORD
    )
    User.objects.filter(pk=su.pk).update(status=User.Status.ACTIVE, is_active=True)
    member = _create_member(username="uxauditmem", email="uxauditmem@example.test")

    grp, _ = Group.objects.get_or_create(slug="ux-g", defaults={"name": "测评交流"})
    node, _ = Node.objects.get_or_create(slug="ux-n", defaults={"group": grp, "name": "VPS 测评"})
    topic = Topic.objects.create(
        node=node, author=member, title="测试主题标题", kind=Topic.Kind.TRADE_SELL, body_md="正文"
    )
    Reply.objects.create(topic=topic, floor_no=1, author=member, body_md="测试回复")
    Report.objects.create(reporter=su, topic=topic, reason="广告内容")
    EscrowOrder.objects.create(
        order_no="BM-ESC-UX-001", topic=topic, seller=su, buyer=member, amount_cents=10000
    )
    Lottery.objects.create(
        topic=topic,
        host=su,
        prize_title="测试奖品",
        winner_count=1,
        draw_at=timezone.now(),
    )
    Asset.objects.create(
        owner=member,
        purpose=Asset.Purpose.ATTACHMENT,
        storage_key="att/ux.png",
        mime_type="image/png",
        size_bytes=512,
        sha256="b" * 64,
    )
    LedgerEntry.objects.create(
        user=member,
        kind=LedgerEntry.Kind.CHECKIN,
        delta_drumsticks=5,
        delta_experience=5,
        balance_after=5,
        idempotency_key="ux-signin-1",
    )
    OutboxEvent.objects.create(
        event_type="account.verification_requested.v1",
        aggregate_type="user",
        aggregate_id=member.pk,
        payload={},
        idempotency_key="ux-outbox-1",
    )
    Invitation.objects.create(
        issuer=su, code_digest="c" * 64, max_uses=1, note="UX测试"
    )
    SiteAnnouncement.objects.create(
        title="测试公告", body_md="公告正文", created_by=su, is_active=True
    )
    CommunityDirectoryItem.objects.create(
        kind=CommunityDirectoryItem.Kind.PARTNER,
        title="合作商家示例",
        url="https://partner.example.test",
    )

    c = Client()
    c.force_login(su)

    routes = [
        ("console:dashboard", {}),
        ("console:reauth", {}),
        ("console:settings", {}),
        ("console:security", {}),
        ("console:oauth", {}),
        ("console:email", {}),
        ("console:users", {}),
        ("console:user-detail", {"user_id": member.pk}),
        ("console:economy", {}),
        ("console:nodes", {}),
        ("console:topics", {}),
        ("console:replies", {}),
        ("console:reports", {}),
        ("console:escrow", {}),
        ("console:lotteries", {}),
        ("console:media", {}),
        ("console:announcements", {}),
        ("console:directory", {}),
        ("console:audit", {}),
        ("console:system", {}),
    ]

    rendered = {}
    for name, kwargs in routes:
        url = reverse(name, kwargs=kwargs)
        resp = c.get(url)
        assert resp.status_code == 200, f"{url} returned {resp.status_code}"
        visible = _extract_visible_text(resp.content.decode("utf-8"))
        rendered[name] = visible
        for term in BANNED_VISIBLE_TERMS:
            assert term not in visible, f"Found banned internal term {term!r} on {url}"
        for rx in BANNED_VISIBLE_REGEXES:
            assert not rx.search(visible), f"Found banned regex {rx.pattern!r} on {url}"

    # Verify required user-centric Chinese copy across key pages and confirm
    # technical endpoint/bucket metadata stays collapsed inside c-tech-details.
    dash_raw = c.get(reverse("console:dashboard")).content.decode("utf-8")
    dash = rendered["console:dashboard"]
    for phrase in ("第三方服务状态", "最近的管理操作记录", "邮件发送队列"):
        assert phrase in dash, f"Missing {phrase!r} on dashboard"
    assert "localhost:587" not in dash
    assert "技术详情" in dash_raw
    assert "localhost:587" in dash_raw

    sec = rendered["console:security"]
    for phrase in (
        "注册与安全验证",
        "注册方式",
        "关闭注册",
        "仅允许邀请码注册",
        "开放注册",
        "服务器安全密钥",
        "测试人机验证配置",
        "网站核心安全密钥",
    ):
        assert phrase in sec, f"Missing {phrase!r} on security page"
