#!/usr/bin/env python3
"""Idempotent fixture seeder for ByteMoot 3-engine Playwright E2E tests."""

from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")

import django  # noqa: E402

django.setup()

from allauth.account.models import EmailAddress  # noqa: E402
from django.core.management.color import no_style  # noqa: E402
from django.db import connection  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.accounts.services import RegistrationService  # noqa: E402
from apps.discussions.models import Reply, Topic  # noqa: E402
from apps.economy.models import FreeFeed  # noqa: E402
from apps.lotteries.models import Lottery  # noqa: E402
from apps.nodes.models import Group, Node  # noqa: E402
from apps.siteconfig.models import (  # noqa: E402
    CommunityDirectoryItem,
    RegistrationPolicy,
    SiteAnnouncement,
    SiteSettings,
)

LONG_BASH_SAMPLE = "\n".join(
    [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "# Long diagnostic command and benchmark log for E2E copy & fold verification",
        *[
            f"echo 'step-{i:02d}: checking latency=12.{i:02d}ms "
            f"node=tokyo-cn2-gia-rack-{i:02d}-very-long-hostname.example.test'"
            for i in range(1, 21)
        ],
    ]
)


def main() -> None:
    SiteSettings.objects.update_or_create(
        pk=1,
        defaults={
            "site_name": "ByteMoot",
        },
    )
    RegistrationPolicy.objects.update_or_create(
        pk=1,
        defaults={"mode": "OPEN", "email_signup_enabled": True},
    )
    group, _ = Group.objects.get_or_create(
        slug="engineering",
        defaults={"name": "Engineering", "sort_order": 1},
    )
    node, _ = Node.objects.get_or_create(
        slug="general",
        defaults={"group": group, "name": "General", "description": "General engineering"},
    )
    user = User.objects.filter(username="e2euser").first()
    if user is None:
        user = RegistrationService.register_email(
            username="e2euser",
            email="e2euser@example.test",
            password="E2e-Correct-Horse-2026!",
        )
    else:
        user.set_password("E2e-Correct-Horse-2026!")
        user.save(update_fields=["password"])
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    EmailAddress.objects.update_or_create(
        user=user,
        email="e2euser@example.test",
        defaults={"verified": True, "primary": True},
    )
    admin_user = User.objects.filter(username="e2eadmin").first()
    if admin_user is None:
        admin_user = RegistrationService.register_email(
            username="e2eadmin",
            email="e2eadmin@example.test",
            password="E2e-Admin-Horse-2026!",
        )
    else:
        admin_user.set_password("E2e-Admin-Horse-2026!")
        admin_user.save(update_fields=["password"])
    User.objects.filter(pk=admin_user.pk).update(
        status=User.Status.ACTIVE, is_active=True, is_superuser=True, is_staff=True
    )
    EmailAddress.objects.update_or_create(
        user=admin_user,
        email="e2eadmin@example.test",
        defaults={"verified": True, "primary": True},
    )
    from apps.escrow.services import get_active_escrow_policy
    from apps.siteconfig.models import IntegrationConfig

    IntegrationConfig.objects.get_or_create(pk=1)
    get_active_escrow_policy(create_if_missing=True)
    feed_giver = User.objects.filter(username="e2efeed").first()
    if feed_giver is None:
        feed_giver = RegistrationService.register_email(
            username="e2efeed",
            email="e2efeed@example.test",
            password="E2e-Correct-Horse-2026!",
        )
    User.objects.filter(pk=feed_giver.pk).update(status=User.Status.ACTIVE, is_active=True)
    EmailAddress.objects.update_or_create(
        user=feed_giver,
        email="e2efeed@example.test",
        defaults={"verified": True, "primary": True},
    )
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})

    topic, _ = Topic.objects.update_or_create(
        id=1,
        defaults={
            "node": node,
            "author": user,
            "title": "Welcome to ByteMoot E2E",
            "kind": Topic.Kind.BENCHMARK,
            "resolution_status": Topic.ResolutionStatus.OPEN,
            "is_pinned": True,
            "body_md": (
                "Testing **Markdown**, [link](https://example.com), and ADR-009 routes.\n\n"
                f"```bash\n{LONG_BASH_SAMPLE}\n```"
            ),
            "reply_count": 1,
            "next_floor_no": 2,
        },
    )
    reply1, _ = Reply.objects.get_or_create(
        topic=topic,
        floor_no=1,
        defaults={"author": user, "body_md": "First E2E seeded reply."},
    )
    FreeFeed.objects.get_or_create(
        giver=feed_giver,
        target_kind=FreeFeed.TargetKind.REPLY,
        target_id=reply1.pk,
        defaults={"recipient": user, "feed_date": timezone.localdate()},
    )

    Topic.objects.update_or_create(
        id=2,
        defaults={
            "node": node,
            "author": user,
            "title": "JP Tokyo 2C2G CN2-GIA 年付剩余价值出",
            "kind": Topic.Kind.TRADE_SELL,
            "resolution_status": Topic.ResolutionStatus.IN_PROGRESS,
            "body_md": "Push 自出，带原邮，详情私信。",
            "reply_count": 4,
            "next_floor_no": 5,
        },
    )
    from apps.escrow.models import TradeListing

    TradeListing.objects.update_or_create(
        topic_id=2,
        defaults={
            "trade_mode": TradeListing.TradeMode.MANDATORY_ESCROW,
            "price_cents": 28800,
            "currency": TradeListing.Currency.CNY,
            "delivery_type": TradeListing.DeliveryType.ORIGINAL_EMAIL,
            "escrow_required_reason": "Lv.1 等级发布交易默认强制站内担保",
        },
    )
    Topic.objects.update_or_create(
        id=3,
        defaults={
            "node": node,
            "author": user,
            "title": "HK BGP 三网测试机已出留档",
            "kind": Topic.Kind.TRADE_SELL,
            "resolution_status": Topic.ResolutionStatus.COMPLETED,
            "is_locked": True,
            "body_md": "已成交归档。",
            "reply_count": 2,
            "next_floor_no": 3,
        },
    )
    Topic.objects.update_or_create(
        id=4,
        defaults={
            "node": node,
            "author": user,
            "title": "Docker Compose Nginx 真实 IP 转发报错求助",
            "kind": Topic.Kind.HELP,
            "resolution_status": Topic.ResolutionStatus.SOLVED,
            "body_md": "已配置 real_ip_header CF-Connecting-IP 解决。",
            "reply_count": 3,
            "next_floor_no": 4,
        },
    )
    lottery_topic, _ = Topic.objects.update_or_create(
        id=5,
        defaults={
            "node": node,
            "author": user,
            "title": "【抽奖】送 E2E 社区专属纪念 T 恤 2 件",
            "kind": Topic.Kind.LOTTERY,
            "resolution_status": Topic.ResolutionStatus.OPEN,
            "body_md": "评论包含口令即可参与本次抽奖演示。",
            "reply_count": 0,
            "next_floor_no": 1,
        },
    )
    Lottery.objects.update_or_create(
        topic=lottery_topic,
        defaults={
            "host": user,
            "prize_title": "ByteMoot 社区定制极客 T 恤 × 2",
            "prize_description": "开奖后通过站内通知联系登记尺码。",
            "winner_count": 2,
            "entry_mode": Lottery.EntryMode.KEYWORD,
            "entry_keyword": "参与ByteMoot抽奖",
            "min_level": 0,
            "exclude_host": True,
            "deduplicate_user": True,
            "draw_at": timezone.now() + timedelta(days=3),
            "status": Lottery.Status.OPEN,
        },
    )
    CommunityDirectoryItem.objects.get_or_create(
        kind=CommunityDirectoryItem.Kind.FRIEND_LINK,
        title="ByteMoot Bench Lab",
        defaults={
            "url": "https://example.com/bench",
            "badge_text": "测速",
            "description": "E2E 友站链接示例",
            "sort_order": 1,
        },
    )
    CommunityDirectoryItem.objects.get_or_create(
        kind=CommunityDirectoryItem.Kind.PARTNER,
        title="GeekRack Cloud",
        defaults={
            "url": "https://example.com/partner",
            "badge_text": "官方认证",
            "description": "E2E 合作商家示例",
            "sort_order": 1,
        },
    )
    SiteAnnouncement.objects.update_or_create(
        title="ByteMoot V3 极客界面升级公告",
        defaults={
            "body_md": "已完成全站 Lucide 图标升级、护眼柔光配色、代码块毛玻璃展开及热门回复高亮。",
            "level": SiteAnnouncement.Level.EVENT,
            "show_banner": True,
            "show_modal": False,
            "is_active": True,
            "version": 1,
            "created_by": user,
        },
    )

    # Reset DB sequences after explicit pk seeding so subsequent POSTs never collide.
    sql_list = connection.ops.sequence_reset_sql(no_style(), [Topic, Reply, Lottery])
    with connection.cursor() as cursor:
        for sql in sql_list:
            cursor.execute(sql)

    print(f"SEEDED user_id={user.pk} topic_id={topic.pk} node={node.slug}")


if __name__ == "__main__":
    main()
