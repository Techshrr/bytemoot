"""Tests for ADR-026 economy ledger, daily checkin concurrency, rewards, and privileges."""

from __future__ import annotations

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest
from django.db import connection, connections
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.services import publish_reply, publish_topic
from apps.economy.models import FreeFeed, LedgerEntry, Wallet
from apps.economy.services import (
    INVITE_REDEEM_COST,
    EconomyError,
    get_or_create_wallet,
    give_free_feed,
    level_for_experience,
    perform_daily_checkin,
    redeem_invitation_with_drumsticks,
)
from apps.nodes.models import Group, Node
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db(transaction=True)
PASSWORD = "economy-test-correct-horse-921!"


@pytest.fixture(autouse=True)
def invitation_keys(settings):
    settings.INVITATION_CURRENT_KEY_VERSION = 1
    settings.INVITATION_CODE_KEYS = {1: "a" * 64}
    settings.INVITATION_EMAIL_KEYS = {1: "b" * 64}


def _create_user(username: str, email: str) -> User:
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(username=username, email=email, password=PASSWORD)
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    user.refresh_from_db()
    return user


def test_daily_checkin_random_range_streak_bonus_and_concurrency():
    user = _create_user("checkin1", "checkin1@example.test")
    day1 = date(2026, 12, 1)

    # 100 concurrent check-in attempts on day1 must produce exactly 1 winner.
    barrier = threading.Barrier(100, timeout=45)

    def attempt(_idx: int):
        connections.close_all()
        try:
            connection.ensure_connection()
            barrier.wait()
            try:
                res = perform_daily_checkin(user_id=user.pk, today=day1)
                return ("OK", res["total_awarded"])
            except EconomyError as exc:
                return (exc.code, 0)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=100) as pool:
        results = list(pool.map(attempt, range(100)))

    counts = Counter(code for code, _ in results)
    assert counts == {"OK": 1, "ALREADY_CHECKED_IN": 99}
    awarded = next(amt for code, amt in results if code == "OK")
    assert 3 <= awarded <= 10

    # Days 2..7 consecutive check-ins trigger +5 streak bonus on day 7.
    running_total = awarded
    for offset in range(1, 7):
        res = perform_daily_checkin(user_id=user.pk, today=day1 + timedelta(days=offset))
        running_total += res["total_awarded"]
        if offset == 6:
            assert res["streak"] == 7
            assert res["streak_bonus"] == 5
        else:
            assert res["streak_bonus"] == 0

    wallet = Wallet.objects.get(user=user)
    assert wallet.drumsticks == running_total
    assert wallet.total_checkins == 7
    assert LedgerEntry.objects.filter(user=user, kind=LedgerEntry.Kind.CHECKIN).count() == 7
    assert (
        LedgerEntry.objects.filter(user=user, kind=LedgerEntry.Kind.CHECKIN_STREAK_BONUS).count()
        == 1
    )


def test_topic_reply_daily_caps_and_no_self_reply_farming():
    group = Group.objects.create(slug="econ-g", name="经济")
    node = Node.objects.create(group=group, slug="econ-n", name="节点")
    author = _create_user("author1", "author1@example.test")
    commenter = _create_user("commenter1", "commenter1@example.test")

    t1 = publish_topic(author_id=author.pk, node_id=node.pk, title="T1", body_md="B1")
    t2 = publish_topic(author_id=author.pk, node_id=node.pk, title="T2", body_md="B2")
    t3 = publish_topic(author_id=author.pk, node_id=node.pk, title="T3", body_md="B3")

    # Daily topic limit = 2 (+5 each -> 10 total).
    assert Wallet.objects.get(user=author).drumsticks == 10
    assert t3.pk

    # Self-reply yields 0 drumsticks.
    publish_reply(author_id=author.pk, node_id=node.pk, topic_id=t1.pk, body_md="self reply")
    assert Wallet.objects.get(user=author).drumsticks == 10

    # Commenter earns +2 per reply on someone else's topic up to 5 per day (10 total).
    for i in range(7):
        target = t1 if i % 2 == 0 else t2
        publish_reply(
            author_id=commenter.pk, node_id=node.pk, topic_id=target.pk, body_md=f"reply {i}"
        )
    assert Wallet.objects.get(user=commenter).drumsticks == 10


def test_free_feed_quotas_and_invite_redemption():
    group = Group.objects.create(slug="feed-g", name="投喂")
    node = Node.objects.create(group=group, slug="feed-n", name="投喂节点")
    giver = _create_user("giver", "giver@example.test")
    receiver = _create_user("receiver", "receiver@example.test")

    t1 = publish_topic(author_id=receiver.pk, node_id=node.pk, title="F1", body_md="Body 1")
    t2 = publish_topic(author_id=receiver.pk, node_id=node.pk, title="F2", body_md="Body 2")

    # Self-feed forbidden.
    with pytest.raises(EconomyError) as exc_info:
        give_free_feed(
            giver_id=receiver.pk,
            recipient_id=receiver.pk,
            target_kind=FreeFeed.TargetKind.TOPIC,
            target_id=t1.pk,
        )
    assert exc_info.value.code == "SELF_FEED_FORBIDDEN"

    # Lv.0 daily free feed quota = 1.
    give_free_feed(
        giver_id=giver.pk,
        recipient_id=receiver.pk,
        target_kind=FreeFeed.TargetKind.TOPIC,
        target_id=t1.pk,
    )
    assert Wallet.objects.get(user=giver).drumsticks == 0
    assert Wallet.objects.get(user=receiver).drumsticks == 11  # 5 + 5 + 1

    # Duplicate target rejected, or 2nd feed hits Lv.0 quota limit.
    with pytest.raises(EconomyError) as dup_exc:
        give_free_feed(
            giver_id=giver.pk,
            recipient_id=receiver.pk,
            target_kind=FreeFeed.TargetKind.TOPIC,
            target_id=t1.pk,
        )
    assert dup_exc.value.code == "FEED_QUOTA_EXHAUSTED"

    # Redeem invitation requires INVITE_ONLY and Lv.3+.
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "INVITE_ONLY"})
    with pytest.raises(EconomyError) as lvl_exc:
        redeem_invitation_with_drumsticks(user_id=giver.pk)
    assert lvl_exc.value.code == "LEVEL_TOO_LOW"

    w = get_or_create_wallet(giver.pk, lock=False)
    w.drumsticks = 200
    w.experience = 450
    w.level = level_for_experience(450)
    assert w.level == 3
    w.save()

    raw_invite = redeem_invitation_with_drumsticks(user_id=giver.pk)
    w.refresh_from_db()
    assert w.drumsticks == 200 - INVITE_REDEEM_COST
    assert w.level == 3  # Spending drumsticks does not demote level.
    assert t2.pk

    # Redeemed code can register a new member under INVITE_ONLY.
    new_member = RegistrationService.register_email(
        username="invited1",
        email="invited1@example.test",
        password=PASSWORD,
        invite_code=raw_invite,
    )
    assert new_member.username == "invited1"


def test_checkin_hub_and_claim_views(monkeypatch):
    monkeypatch.setattr("apps.web.views._auth_budget", lambda *args, **kwargs: True)
    user = _create_user("webcheckin", "webcheckin@example.test")
    c = Client()
    c.force_login(user)

    resp = c.get(reverse("checkin-hub"))
    assert resp.status_code == 200
    assert "立即签到领取随机鸡腿" in resp.content.decode("utf-8")

    claim = c.post(reverse("checkin-claim"), follow=True)
    assert claim.status_code == 200
    assert "签到成功" in claim.content.decode("utf-8")

    home_resp = c.get(reverse("home"))
    assert home_resp.status_code == 200
    home_html = home_resp.content.decode("utf-8")
    assert "今日签到" in home_html
    assert "免费投喂" in home_html
