"""Tests for ADR-029 comment-based community lotteries, draw fairness, and management console."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Topic
from apps.discussions.services import publish_reply, publish_topic
from apps.economy.models import Wallet
from apps.lotteries.models import Lottery, LotteryWinner
from apps.lotteries.services import (
    LotteryError,
    cancel_lottery,
    create_lottery_for_topic,
    draw_due_lotteries,
    draw_lottery,
    eligible_entries,
    redraw_forfeited_winner,
    update_winner_fulfillment,
)
from apps.moderation.models import RoleGrant
from apps.nodes.models import Group, Node
from apps.notifications.models import Notification
from apps.siteconfig.models import ChangeLog, RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "lottery-test-correct-horse-921!"


def _create_user(username: str, email: str, *, level: int = 0) -> User:
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(username=username, email=email, password=PASSWORD)
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    user.refresh_from_db()
    if level > 0:
        Wallet.objects.update_or_create(
            user=user, defaults={"level": level, "experience": 500}
        )
    return user


def _make_node() -> Node:
    group, _ = Group.objects.get_or_create(slug="lot-g", defaults={"name": "Lottery"})
    node, _ = Node.objects.get_or_create(slug="lot-n", defaults={"group": group, "name": "抽奖"})
    return node


def test_lottery_entry_filtering_draw_fulfill_and_redraw():
    node = _make_node()
    host = _create_user("lothost", "lothost@example.test", level=3)
    low_user = _create_user("lotlow", "lotlow@example.test", level=0)
    alice = _create_user("lotalice", "lotalice@example.test", level=2)
    bob = _create_user("lotbob", "lotbob@example.test", level=3)
    carol = _create_user("lotcarol", "lotcarol@example.test", level=2)
    stranger = _create_user("lotstranger", "lotstranger@example.test", level=2)

    topic = publish_topic(
        node_id=node.pk,
        author_id=host.pk,
        title="🎁 送 1 台年付 VPS 机器",
        body_md="欢迎参与口令抽奖！",
        kind=Topic.Kind.LOTTERY,
    )
    lottery = create_lottery_for_topic(
        topic=topic,
        host_id=host.pk,
        prize_title="JP Tokyo VPS 1 年使用权",
        prize_description="开奖后联系楼主领取兑换码",
        winner_count=2,
        entry_mode=Lottery.EntryMode.KEYWORD,
        entry_keyword="祝ByteMoot红火",
        min_level=1,
        exclude_host=True,
        deduplicate_user=True,
        draw_at=timezone.now() + timedelta(days=2),
    )

    # Host reply (excluded), low-level reply (excluded), missing keyword (excluded).
    publish_reply(
        author_id=host.pk, node_id=node.pk, topic_id=topic.pk, body_md="祝ByteMoot红火"
    )
    publish_reply(
        author_id=low_user.pk, node_id=node.pk, topic_id=topic.pk, body_md="祝ByteMoot红火"
    )
    publish_reply(author_id=alice.pk, node_id=node.pk, topic_id=topic.pk, body_md="纯顶一下不参与")

    # Alice valid reply twice -> deduplicated to 1 entry (#4).
    r_alice = publish_reply(
        author_id=alice.pk, node_id=node.pk, topic_id=topic.pk, body_md="参与：祝bytemoot红火"
    )
    publish_reply(
        author_id=alice.pk, node_id=node.pk, topic_id=topic.pk, body_md="再回一条 祝ByteMoot红火"
    )
    publish_reply(
        author_id=bob.pk, node_id=node.pk, topic_id=topic.pk, body_md="分母来了 祝ByteMoot红火"
    )
    publish_reply(
        author_id=carol.pk, node_id=node.pk, topic_id=topic.pk, body_md="祝ByteMoot红火 感谢大佬"
    )

    entries = eligible_entries(lottery)
    assert [e.author_id for e in entries] == [alice.pk, bob.pk, carol.pk]
    assert entries[0].pk == r_alice.pk

    # Unrelated user cannot manage or draw.
    c_stranger = Client()
    c_stranger.force_login(stranger)
    assert c_stranger.get(reverse("lottery-manage-detail", args=[lottery.pk])).status_code == 403
    assert c_stranger.post(reverse("lottery-draw", args=[lottery.pk])).status_code == 403

    # Host draws 2 winners via management action.
    c_host = Client()
    c_host.force_login(host)
    draw_resp = c_host.post(reverse("lottery-draw", args=[lottery.pk]))
    assert draw_resp.status_code == 302

    lottery.refresh_from_db()
    assert lottery.status == Lottery.Status.DRAWN
    assert len(lottery.draw_seed) == 64
    winners = list(lottery.winners.order_by("rank"))
    assert len(winners) == 2
    assert len({w.user_id for w in winners}) == 2
    assert Notification.objects.filter(kind="lottery.won", topic=topic).count() == 2

    # Second draw must be blocked.
    with pytest.raises(LotteryError):
        draw_lottery(lottery.pk, actor_id=host.pk)

    # Mark winner #1 fulfilled, forfeit #2 and redraw the remaining 3rd eligible member.
    update_winner_fulfillment(
        lottery.pk,
        winners[0].pk,
        actor=host,
        claim_status=LotteryWinner.ClaimStatus.FULFILLED,
        note="已通过站内私信兑奖",
    )
    winners[0].refresh_from_db()
    assert winners[0].claim_status == LotteryWinner.ClaimStatus.FULFILLED

    replacement = redraw_forfeited_winner(lottery.pk, winners[1].pk, actor=host)
    winners[1].refresh_from_db()
    assert winners[1].claim_status == LotteryWinner.ClaimStatus.FORFEITED
    assert replacement.user_id not in {winners[0].user_id, winners[1].user_id}
    assert ChangeLog.objects.filter(subject="lottery_redrawn").exists()

    # Non-host node moderator CAN access management view.
    mod = _create_user("lotmod", "lotmod@example.test", level=2)
    RoleGrant.objects.create(
        user=mod, role="MODERATOR", scope_type="NODE", node=node, granted_by=host
    )
    c_mod = Client()
    c_mod.force_login(mod)
    assert c_mod.get(reverse("lottery-manage-detail", args=[lottery.pk])).status_code == 200


def test_due_lotteries_autodraw_and_cancel_audit():
    node = _make_node()
    host = _create_user("autodrawhost", "autodrawhost@example.test", level=2)
    p1 = _create_user("autodrawp1", "autodrawp1@example.test", level=1)

    t1 = publish_topic(
        node_id=node.pk,
        author_id=host.pk,
        title="到期自动开奖测试贴",
        body_md="评论即参与。",
        kind=Topic.Kind.LOTTERY,
    )
    lot_due = create_lottery_for_topic(
        topic=t1,
        host_id=host.pk,
        prize_title="鸡腿周边一份",
        winner_count=1,
        entry_mode=Lottery.EntryMode.COMMENT,
        draw_at=timezone.now() - timedelta(minutes=5),
    )
    publish_reply(author_id=p1.pk, node_id=node.pk, topic_id=t1.pk, body_md="支持一下！")

    drawn_count = draw_due_lotteries()
    assert drawn_count == 1
    lot_due.refresh_from_db()
    assert lot_due.status == Lottery.Status.DRAWN
    assert lot_due.winners.count() == 1

    # Cancellation writes audit log and forbids non-manager.
    t2 = publish_topic(
        node_id=node.pk,
        author_id=host.pk,
        title="待取消抽奖",
        body_md="测试取消。",
        kind=Topic.Kind.LOTTERY,
    )
    lot_open = create_lottery_for_topic(
        topic=t2,
        host_id=host.pk,
        prize_title="测试奖品",
        draw_at=timezone.now() + timedelta(days=1),
    )
    with pytest.raises(PermissionDenied):
        cancel_lottery(lot_open.pk, actor=p1, reason="unauthorized")
    cancel_lottery(lot_open.pk, actor=host, reason="库存下架")
    lot_open.refresh_from_db()
    assert lot_open.status == Lottery.Status.CANCELLED
    assert ChangeLog.objects.filter(subject="lottery_cancelled").exists()
