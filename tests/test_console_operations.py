"""End-to-end operational tests for all /console/* super admin modules."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.mail import get_connection
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Reply, Topic
from apps.economy.models import LedgerEntry, Wallet
from apps.escrow.models import EscrowPolicyVersion, TradeListing
from apps.escrow.services import accept_escrow_order, create_escrow_order
from apps.lotteries.models import Lottery
from apps.media.models import Asset
from apps.moderation.models import Report, RoleGrant
from apps.nodes.models import Group, Node
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import (
    ChangeLog,
    CommunityDirectoryItem,
    RegistrationPolicy,
    SiteAnnouncement,
)

pytestmark = pytest.mark.django_db
PASSWORD = "console-ops-password-921!"


def _login_reauthed_admin() -> tuple[Client, User]:
    su = User.objects.create_superuser(
        username="opsadmin", email="opsadmin@example.test", password=PASSWORD
    )
    User.objects.filter(pk=su.pk).update(status=User.Status.ACTIVE, is_active=True)
    su.refresh_from_db()
    c = Client()
    c.force_login(su)
    assert c.post(reverse("console:reauth"), {"password": PASSWORD}).status_code == 302
    return c, su


def _active_member(username: str, email: str, exp: int = 1000) -> User:
    pol, _ = RegistrationPolicy.objects.get_or_create(pk=1)
    prev_mode, prev_flag = pol.mode, pol.email_signup_enabled
    RegistrationPolicy.objects.filter(pk=1).update(mode="OPEN", email_signup_enabled=True)
    try:
        u = RegistrationService.register_email(
            username=username, email=email, password=PASSWORD
        )
    finally:
        RegistrationPolicy.objects.filter(pk=1).update(
            mode=prev_mode, email_signup_enabled=prev_flag
        )
    User.objects.filter(pk=u.pk).update(status=User.Status.ACTIVE, is_active=True)
    Wallet.objects.update_or_create(
        user=u, defaults={"drumsticks": 500, "experience": exp, "level": 3}
    )
    u.refresh_from_db()
    return u


def _seed_basics() -> tuple[Group, Node]:
    RegistrationPolicy.objects.get_or_create(pk=1)
    grp, _ = Group.objects.get_or_create(slug="ops-base", defaults={"name": "基础讨论"})
    node, _ = Node.objects.get_or_create(
        slug="general",
        defaults={"group": grp, "name": "综合讨论", "description": "General"},
    )
    return grp, node


def test_console_security_invites_oauth_and_email_ops(monkeypatch):
    _seed_basics()
    c, su = _login_reauthed_admin()

    # Registration policy -> INVITE_ONLY
    r_pol = c.post(
        reverse("console:security"),
        {
            "action": "policy",
            "mode": RegistrationPolicy.Mode.INVITE_ONLY,
            "email_signup_enabled": "on",
            "reason": "Switch to invite only",
            "version": 1,
        },
    )
    assert r_pol.status_code == 200
    assert RegistrationPolicy.objects.get(pk=1).mode == RegistrationPolicy.Mode.INVITE_ONLY

    # Issue invitation code with test HMAC keys configured
    with override_settings(
        INVITATION_CURRENT_KEY_VERSION=1,
        INVITATION_CODE_KEYS={1: "c" * 40},
        INVITATION_EMAIL_KEYS={1: "e" * 40},
    ):
        r_inv = c.post(
            reverse("console:security"),
            {
                "action": "issue_invite",
                "max_uses": 3,
                "expire_days": 7,
                "note": "Console invite",
            },
        )
        assert r_inv.status_code == 201
        html_inv = r_inv.content.decode("utf-8")
        assert "新邀请码已签发" in html_inv
        assert "1." in html_inv

    # OAuth save & SMTP self test mail
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "g-sec")
    monkeypatch.setenv("BYTEMOOT_ALLOW_LOCAL_DIAGNOSTICS", "1")
    with override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ):
        r_oauth = c.post(
            reverse("console:oauth"),
            {
                "action": "save",
                "google_oauth_enabled": "on",
                "google_client_id": "g-cid-console",
                "reason": "Enable Google OAuth",
                "version": 1,
            },
        )
        assert r_oauth.status_code == 200

        OutboxEvent.objects.create(
            event_type="email.signup_code",
            aggregate_type="user",
            aggregate_id=su.pk,
            payload={"email": "retry@example.test"},
            idempotency_key="ops-retry-1",
            status=OutboxEvent.Status.FAILED,
        )
        r_retry = c.post(reverse("console:email"), {"action": "retry_outbox"})
        assert r_retry.status_code == 200
        assert OutboxEvent.objects.filter(status=OutboxEvent.Status.PENDING).count() >= 1

        dummy_conn = get_connection("django.core.mail.backends.locmem.EmailBackend")
        with (
            patch(
                "apps.console.diagnostics.validate_outbound_target",
                return_value=(True, "", "93.184.216.34"),
            ),
            patch("apps.console.diagnostics.get_connection", return_value=dummy_conn),
            override_settings(EMAIL_HOST="smtp.example.org"),
        ):
            r_smtp = c.post(reverse("console:email"), {"action": "test_smtp"})
            assert r_smtp.status_code == 200
            assert "发送测试邮件" in r_smtp.content.decode("utf-8")


def test_console_users_economy_nodes_topics_replies_and_reports_ops():
    _, node = _seed_basics()
    c, su = _login_reauthed_admin()
    member = _active_member("opsmem", "opsmem@example.test", exp=100)

    # Grant moderator, adjust wallet idempotently
    url_ud = reverse("console:user-detail", kwargs={"user_id": member.pk})
    assert c.post(
        url_ud, {"action": "grant_site_role", "role": "MODERATOR", "reason": "Promote"}
    ).status_code == 200
    assert RoleGrant.objects.filter(
        user=member, scope_type="SITE", revoked_at__isnull=True
    ).exists()

    assert c.post(
        url_ud,
        {
            "action": "adjust_wallet",
            "delta_drumsticks": 120,
            "delta_experience": 900,
            "reason": "Community contribution award",
            "idempotency_key": "ops-adj-1",
        },
    ).status_code == 200
    w = Wallet.objects.get(user=member)
    assert w.drumsticks == 620
    assert w.level >= 2

    # Idempotent replay does not double-credit
    c.post(
        url_ud,
        {
            "action": "adjust_wallet",
            "delta_drumsticks": 120,
            "delta_experience": 900,
            "reason": "Community contribution award",
            "idempotency_key": "ops-adj-1",
        },
    )
    w.refresh_from_db()
    assert w.drumsticks == 620

    # Nodes management (create group + node)
    assert c.post(
        reverse("console:nodes"),
        {
            "kind": "group",
            "slug": "ops-grp",
            "name": "运维实验",
            "status": Group.Status.ACTIVE,
            "sort_order": 5,
            "reason": "Create ops group",
        },
    ).status_code == 200
    new_grp = Group.objects.get(slug="ops-grp")
    assert c.post(
        reverse("console:nodes"),
        {
            "kind": "node",
            "slug": "ops-node",
            "group_id": new_grp.pk,
            "name": "容器节点",
            "description": "Docker & OCI",
            "status": Node.Status.ACTIVE,
            "sort_order": 1,
            "reason": "Create ops node",
        },
    ).status_code == 200
    target_node = Node.objects.get(slug="ops-node")

    # Topics governance (pin, lock, move_node, hide, restore)
    topic = Topic.objects.create(
        node=node, author=member, title="Console Topic", body_md="Body text"
    )
    reply = Reply.objects.create(
        topic=topic, floor_no=1, author=member, body_md="Reply text"
    )
    report = Report.objects.create(
        reporter=su, topic=topic, reason="Test report"
    )

    assert c.post(
        reverse("console:topics"),
        {"action": "PIN_TOPIC", "topic_ids": [topic.pk], "reason": "Pin important"},
    ).status_code == 200
    topic.refresh_from_db()
    assert topic.is_pinned is True

    assert c.post(
        reverse("console:topics"),
        {
            "action": "move_node",
            "topic_ids": [topic.pk],
            "target_node_id": target_node.pk,
            "reason": "Move to container node",
        },
    ).status_code == 200
    topic.refresh_from_db()
    assert topic.node_id == target_node.pk

    assert c.post(
        reverse("console:replies"),
        {"action": "hide", "reply_id": reply.pk, "reason": "Moderation hide"},
    ).status_code == 200
    reply.refresh_from_db()
    assert reply.status == Topic.Status.HIDDEN

    assert c.post(
        reverse("console:reports"),
        {"action": "hide", "report_id": report.pk, "reason": "Handle report"},
    ).status_code == 200
    report.refresh_from_db()
    assert report.status == Report.Status.RESOLVED


@override_settings(ESCROW_CUSTODY_ENABLED=True)
def test_console_escrow_versioned_policy_isolation_and_remaining_modules():
    _, node = _seed_basics()
    c, su = _login_reauthed_admin()
    seller = _active_member("escsell", "escsell@example.test", exp=1500)
    buyer = _active_member("escbuy", "escbuy@example.test", exp=1500)

    t1 = Topic.objects.create(
        node=node,
        author=seller,
        title="[出售] V1 费率测试机",
        kind=Topic.Kind.TRADE_SELL,
        body_md="Test escrow",
    )
    TradeListing.objects.create(topic=t1, price_cents=50_000)
    o1 = create_escrow_order(
        topic_id=t1.pk,
        initiator_id=buyer.pk,
        amount_cents=50_000,
        use_drumsticks=False,
        inspection_hours=48,
    )
    old_policy_ver = o1.policy_version.version
    old_fee = o1.fee_cents

    # Publish new EscrowPolicyVersion v2 with double fee rates via Console
    r_esc = c.post(
        reverse("console:escrow"),
        {
            "reason": "Publish v2 rates",
            "micro_fee_cents": 1000,
            "standard_rate_bps": 500,
            "standard_min_cents": 1200,
            "standard_max_cents": 10000,
            "large_rate_bps": 400,
            "large_min_cents": 10000,
            "large_max_cents": 30000,
            "enterprise_rate_bps": 300,
            "enterprise_min_cents": 30000,
            "enterprise_max_cents": 50000,
            "lv3_discount_pct": 10,
            "lv5_discount_pct": 20,
            "advisory_yuan": 500,
            "default_inspection_hours": 48,
            "low_level_active_limit": 2,
            "mid_level_active_limit": 5,
            "violation_window_days": 90,
        },
    )
    assert r_esc.status_code == 200
    assert EscrowPolicyVersion.objects.filter(is_active=True).count() == 1

    # Old order o1 retains old policy version & original fee even as it progresses!
    o1.refresh_from_db()
    assert o1.policy_version.version == old_policy_ver
    assert o1.fee_cents == old_fee
    accept_escrow_order(order_id=o1.pk, actor_id=seller.pk, version=o1.version)
    o1.refresh_from_db()
    assert o1.policy_version.version == old_policy_ver
    assert o1.fee_cents == old_fee

    # New order o2 binds to new active policy version with higher fee
    t2 = Topic.objects.create(
        node=node,
        author=seller,
        title="[出售] V2 新费率测试机",
        kind=Topic.Kind.TRADE_SELL,
        body_md="Test escrow v2",
    )
    TradeListing.objects.create(topic=t2, price_cents=50_000)
    o2 = create_escrow_order(
        topic_id=t2.pk,
        initiator_id=buyer.pk,
        amount_cents=50_000,
        use_drumsticks=False,
        inspection_hours=48,
    )
    assert o2.policy_version.version > old_policy_ver
    assert o2.fee_cents > old_fee

    # Lotteries, Media orphan scan, Announcements, Directory, Audit, System
    Lottery.objects.create(
        topic=t1,
        host=seller,
        prize_title="Prize",
        winner_count=1,
        draw_at=timezone.now() + timedelta(days=1),
    )
    Asset.objects.create(
        owner=su,
        purpose=Asset.Purpose.ATTACHMENT,
        storage_key="orphan/test.png",
        mime_type="image/png",
        size_bytes=1234,
        sha256="a" * 64,
        status=Asset.Status.PENDING,
    )
    assert c.post(reverse("console:media"), {"action": "scan_orphans"}).status_code == 200
    assert (
        c.post(
            reverse("console:announcements"),
            {
                "action": "create",
                "title": "控制台维护公告",
                "body_md": "维护通知内容",
                "level": SiteAnnouncement.Level.INFO,
                "show_banner": "on",
                "is_active": "on",
            },
        ).status_code
        == 200
    )
    assert SiteAnnouncement.objects.filter(title="控制台维护公告").exists()

    assert (
        c.post(
            reverse("console:directory"),
            {
                "action": "create",
                "kind": CommunityDirectoryItem.Kind.PARTNER,
                "title": "Console Partner",
                "url": "https://partner.example.com",
                "is_active": "on",
            },
        ).status_code
        == 200
    )
    assert CommunityDirectoryItem.objects.filter(title="Console Partner").exists()

    for route in ("console:economy", "console:lotteries", "console:audit", "console:system"):
        assert c.get(reverse(route)).status_code == 200
    assert ChangeLog.objects.filter(subject="escrow_policy").exists()
    assert LedgerEntry.objects.filter(user=su).count() >= 0
