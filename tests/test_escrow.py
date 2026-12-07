"""Tests for ADR-033 Escrow fee schedule, policy gating, order lifecycle, and emails."""

from __future__ import annotations

from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Topic
from apps.discussions.services import publish_topic
from apps.economy.models import LedgerEntry, Wallet
from apps.escrow.fees import calculate_escrow_fee
from apps.escrow.models import EscrowOrder, TradeListing
from apps.escrow.services import (
    EscrowError,
    accept_escrow_order,
    arbitrate_dispute,
    cancel_escrow_order,
    confirm_completion,
    confirm_deposit,
    create_escrow_order,
    mark_delivered,
    open_dispute,
)
from apps.nodes.models import Group, Node
from apps.notifications.models import OutboxEvent
from apps.notifications.worker import process_next_registration
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "escrow-test-password-921!"


def _make_user(
    username: str, *, level: int = 0, drumsticks: int = 0, superuser: bool = False
) -> User:
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(
        username=username, email=f"{username}@example.test", password=PASSWORD
    )
    User.objects.filter(pk=user.pk).update(
        status=User.Status.ACTIVE, is_active=True, is_superuser=superuser
    )
    EmailAddress.objects.filter(user=user).update(verified=True)
    Wallet.objects.update_or_create(
        pk=user.pk,
        defaults={
            "level": level,
            "experience": level * 100,
            "drumsticks": drumsticks,
        },
    )
    user.refresh_from_db()
    return user


def test_escrow_4_tier_fee_calculator_discounts_and_drumsticks():
    # Tier 1: ¥1 – ¥199.99 -> fixed ¥5 (500 cents)
    t1 = calculate_escrow_fee(amount_cents=12000, payer_level=0)
    assert t1.base_fee_cents == 500
    assert t1.final_fee_cents == 500

    # Tier 2: ¥200 – ¥1,999.99 -> 2.5%, floor ¥6, cap ¥50
    t2 = calculate_escrow_fee(amount_cents=100000, payer_level=0)  # ¥1000 -> ¥25
    assert t2.base_fee_cents == 2500
    assert t2.final_fee_cents == 2500

    # Lv.3 -> 90% (¥22.50), plus 50 drumsticks (-¥5) -> ¥17.50
    t2_disc = calculate_escrow_fee(amount_cents=100000, payer_level=3, use_drumsticks=True)
    assert t2_disc.level_discount_rate_pct == 10
    assert t2_disc.level_discount_cents == 250
    assert t2_disc.drumstick_discount_cents == 500
    assert t2_disc.final_fee_cents == 1750

    # Tier 3: ¥2,000 – ¥9,999.99 -> 2.0%, Lv.5 80% discount
    t3 = calculate_escrow_fee(amount_cents=400000, payer_level=5)  # ¥4000 * 2% = ¥80 * 80% = ¥64
    assert t3.base_fee_cents == 8000
    assert t3.final_fee_cents == 6400

    # Tier 4: >= ¥10,000 -> 1.5%, capped at ¥300 (30000 cents)
    t4 = calculate_escrow_fee(amount_cents=5000000, payer_level=0)  # ¥50000 -> cap ¥300
    assert t4.base_fee_cents == 30000
    assert t4.final_fee_cents == 30000


def test_level_gated_trade_posting_policy_option_a():
    group = Group.objects.create(slug="tr-g", name="Trade Group")
    node = Node.objects.create(group=group, slug="tr-n", name="Trade Node")

    lv0 = _make_user("tr_lv0", level=0)
    lv1 = _make_user("tr_lv1", level=1)
    lv3 = _make_user("tr_lv3", level=3)

    # Lv.0 cannot post SELL or GROUP, but can post BUY with mandatory escrow.
    with pytest.raises(ValidationError):
        publish_topic(
            author_id=lv0.pk,
            node_id=node.pk,
            title="Sell Lv0",
            body_md="x",
            kind=Topic.Kind.TRADE_SELL,
        )
    with pytest.raises(ValidationError):
        publish_topic(
            author_id=lv0.pk,
            node_id=node.pk,
            title="Group Lv0",
            body_md="x",
            kind=Topic.Kind.TRADE_GROUP,
        )
    buy_lv0 = publish_topic(
        author_id=lv0.pk, node_id=node.pk, title="Buy Lv0", body_md="x", kind=Topic.Kind.TRADE_BUY
    )
    assert buy_lv0.trade_listing.trade_mode == TradeListing.TradeMode.MANDATORY_ESCROW

    # Lv.1 forced MANDATORY_ESCROW even if requesting DIRECT, and max 2 active.
    sell_1 = publish_topic(
        author_id=lv1.pk,
        node_id=node.pk,
        title="Lv1 Sell 1",
        body_md="x",
        kind=Topic.Kind.TRADE_SELL,
        trade_mode=TradeListing.TradeMode.DIRECT,
        price_cents=15000,
    )
    assert sell_1.trade_listing.trade_mode == TradeListing.TradeMode.MANDATORY_ESCROW
    publish_topic(
        author_id=lv1.pk,
        node_id=node.pk,
        title="Lv1 Sell 2",
        body_md="x",
        kind=Topic.Kind.TRADE_SELL,
    )
    with pytest.raises(ValidationError):
        publish_topic(
            author_id=lv1.pk,
            node_id=node.pk,
            title="Lv1 Sell 3",
            body_md="x",
            kind=Topic.Kind.TRADE_SELL,
        )

    # Lv.3 allowed DIRECT or OPTIONAL_ESCROW.
    sell_lv3 = publish_topic(
        author_id=lv3.pk,
        node_id=node.pk,
        title="Lv3 Direct",
        body_md="x",
        kind=Topic.Kind.TRADE_SELL,
        trade_mode=TradeListing.TradeMode.DIRECT,
    )
    assert sell_lv3.trade_listing.trade_mode == TradeListing.TradeMode.DIRECT


@override_settings(ESCROW_CUSTODY_ENABLED=True)
def test_escrow_full_lifecycle_arbitration_cancellation_and_privacy():
    group = Group.objects.create(slug="esc-g", name="Escrow Group")
    node = Node.objects.create(group=group, slug="esc-n", name="Escrow Node")
    seller = _make_user("esc_seller", level=3)
    buyer = _make_user("esc_buyer", level=2, drumsticks=100)
    outsider = _make_user("esc_other", level=1)
    arbiter = _make_user("esc_arb", level=6, superuser=True)

    topic = publish_topic(
        author_id=seller.pk,
        node_id=node.pk,
        title="[出售] 2C2G CN2-GIA 年付机",
        body_md="带原邮支持担保",
        kind=Topic.Kind.TRADE_SELL,
        price_cents=30000,
    )

    # 1. Create with drumstick discount, then cancel before funding -> drumsticks refunded cleanly.
    OutboxEvent.objects.all().delete()
    order1 = create_escrow_order(
        topic_id=topic.pk,
        initiator_id=buyer.pk,
        amount_cents=30000,
        fee_payer=EscrowOrder.FeePayer.BUYER,
        inspection_hours=24,
        use_drumsticks=True,
    )
    buyer_wallet = Wallet.objects.get(pk=buyer.pk)
    assert buyer_wallet.drumsticks == 50
    assert order1.fee_cents == 250  # ¥7.50 - ¥5 = ¥2.50

    cancel_escrow_order(order_id=order1.pk, actor_id=buyer.pk, version=order1.version)
    buyer_wallet.refresh_from_db()
    assert buyer_wallet.drumsticks == 100
    assert LedgerEntry.objects.filter(
        user_id=buyer.pk, kind=LedgerEntry.Kind.ESCROW_FEE_DISCOUNT
    ).count() == 2

    # 2. Full lifecycle: create -> accept -> deposit -> deliver -> complete
    order2 = create_escrow_order(
        topic_id=topic.pk,
        initiator_id=buyer.pk,
        amount_cents=30000,
        fee_payer=EscrowOrder.FeePayer.SELLER,
    )
    # Outsider cannot view escrow detail page (404)
    c_out = Client()
    c_out.force_login(outsider)
    assert c_out.get(reverse("escrow-detail", args=[order2.pk])).status_code == 404

    # Version conflict rejected
    with pytest.raises(EscrowError):
        accept_escrow_order(order_id=order2.pk, actor_id=seller.pk, version=99)

    order2 = accept_escrow_order(order_id=order2.pk, actor_id=seller.pk, version=order2.version)
    order2 = confirm_deposit(order_id=order2.pk, arbiter_id=arbiter.pk, version=order2.version)
    topic.refresh_from_db()
    assert topic.resolution_status == Topic.ResolutionStatus.IN_PROGRESS

    order2 = mark_delivered(
        order_id=order2.pk,
        seller_id=seller.pk,
        version=order2.version,
        delivery_summary="已完成面板 Push",
    )
    order2 = confirm_completion(order_id=order2.pk, buyer_id=buyer.pk, version=order2.version)
    topic.refresh_from_db()
    assert topic.resolution_status == Topic.ResolutionStatus.COMPLETED
    assert order2.status == EscrowOrder.Status.COMPLETED

    # Outbox delivers escrow notification email
    mail.outbox.clear()
    assert process_next_registration("https://bytemoot.example") is True
    assert len(mail.outbox) == 1
    assert "担保交易更新" in mail.outbox[0].subject

    # 3. Dispute arbitration downgrades violator for 90 days
    topic2 = publish_topic(
        author_id=seller.pk,
        node_id=node.pk,
        title="[出售] 第二台机器",
        body_md="测试仲裁降级",
        kind=Topic.Kind.TRADE_SELL,
        trade_mode=TradeListing.TradeMode.DIRECT,
    )
    order3 = create_escrow_order(topic_id=topic2.pk, initiator_id=buyer.pk, amount_cents=20000)
    order3 = accept_escrow_order(order_id=order3.pk, actor_id=seller.pk, version=order3.version)
    order3 = confirm_deposit(order_id=order3.pk, arbiter_id=arbiter.pk, version=order3.version)
    order3 = open_dispute(
        order_id=order3.pk, actor_id=buyer.pk, version=order3.version, reason="IP 被墙与描述不符"
    )
    order3 = arbitrate_dispute(
        order_id=order3.pk,
        arbiter_id=arbiter.pk,
        version=order3.version,
        decision="refund",
        note="核实配置与线路不符，支持退款",
        violator_role="SELLER",
    )
    assert order3.status == EscrowOrder.Status.REFUNDED
    assert order3.violator_id == seller.pk

    # Seller Lv.3 with violation within 90 days is now forced to MANDATORY_ESCROW
    topic3 = publish_topic(
        author_id=seller.pk,
        node_id=node.pk,
        title="[出售] 违规后发帖",
        body_md="验证降级",
        kind=Topic.Kind.TRADE_SELL,
        trade_mode=TradeListing.TradeMode.DIRECT,
    )
    assert topic3.trade_listing.trade_mode == TradeListing.TradeMode.MANDATORY_ESCROW
    EscrowOrder.objects.filter(pk=order3.pk).update(
        updated_at=timezone.now() - timedelta(days=91)
    )


def test_escrow_custody_disabled_by_default_blocks_service_and_web():
    group = Group.objects.create(slug="cust-g", name="Custody Group")
    node = Node.objects.create(group=group, slug="cust-n", name="Custody Node")
    seller = _make_user("cust_seller", level=3)
    buyer = _make_user("cust_buyer", level=2)
    topic = publish_topic(
        author_id=seller.pk,
        node_id=node.pk,
        title="[出售] 托管门禁测试机",
        body_md="默认关闭实际资金托管",
        kind=Topic.Kind.TRADE_SELL,
        price_cents=10000,
    )

    with pytest.raises(EscrowError, match="尚未开放"):
        create_escrow_order(
            topic_id=topic.pk,
            initiator_id=buyer.pk,
            amount_cents=10000,
        )

    c = Client()
    c.force_login(buyer)
    hub_resp = c.get(reverse("escrow-hub"))
    assert hub_resp.status_code == 200
    assert "暂未开放" in hub_resp.content.decode("utf-8")

    post_resp = c.post(
        reverse("escrow-create", args=[topic.pk]),
        {"amount_yuan": "100.00", "fee_payer": "BUYER", "inspection_hours": "24"},
    )
    assert post_resp.status_code == 302
    assert post_resp["Location"] == reverse("topic-detail", args=[topic.pk])
    assert EscrowOrder.objects.filter(topic=topic).count() == 0
