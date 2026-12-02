#!/usr/bin/env python3
"""Idempotent fixture seeder for ByteMoot 3-engine Playwright E2E tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")

import django  # noqa: E402

django.setup()

from allauth.account.models import EmailAddress  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.accounts.services import RegistrationService  # noqa: E402
from apps.discussions.models import Reply, Topic  # noqa: E402
from apps.nodes.models import Group, Node  # noqa: E402
from apps.siteconfig.models import RegistrationPolicy, SiteSettings  # noqa: E402


def main() -> None:
    SiteSettings.objects.update_or_create(
        pk=1,
        defaults={
            "site_name": "ByteMoot",
            "site_tagline": "Calm developer discussions",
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
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})

    topic, _ = Topic.objects.get_or_create(
        id=1,
        defaults={
            "node": node,
            "author": user,
            "title": "Welcome to ByteMoot E2E",
            "body_md": "Testing **Markdown**, [link](https://example.com), and ADR-009 routes.",
            "reply_count": 1,
            "next_floor_no": 2,
        },
    )
    Reply.objects.get_or_create(
        topic=topic,
        floor_no=1,
        defaults={"author": user, "body_md": "First E2E seeded reply."},
    )
    print(f"SEEDED user_id={user.pk} topic_id={topic.pk} node={node.slug}")


if __name__ == "__main__":
    main()
