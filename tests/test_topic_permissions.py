"""Tests for ADR-027 topic read permissions (PUBLIC / LOGIN / REPLY / LEVEL)."""

from __future__ import annotations

import io

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.discussions.models import Topic
from apps.discussions.services import publish_reply, publish_topic
from apps.economy.services import get_or_create_wallet, level_for_experience
from apps.media.attachments import attach_image
from apps.moderation.services import set_node_moderator
from apps.nodes.models import Group, Node
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "perm-test-correct-horse-921!"


def _create_user(username: str, email: str, *, level: int = 0) -> User:
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(username=username, email=email, password=PASSWORD)
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    user.refresh_from_db()
    if level > 0:
        exp_map = {1: 60, 2: 180, 3: 450, 4: 1100, 5: 2600, 6: 6500}
        w = get_or_create_wallet(user.pk, lock=False)
        w.experience = exp_map[level]
        w.level = level_for_experience(w.experience)
        w.save()
    return user


def _make_png() -> SimpleUploadedFile:
    img = Image.new("RGB", (32, 32), (10, 20, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return SimpleUploadedFile("secret.png", buf.getvalue(), content_type="image/png")


def test_author_level_limits_when_setting_topic_read_permission():
    group = Group.objects.create(slug="perm-g", name="权限")
    node = Node.objects.create(group=group, slug="perm-n", name="权限节点")
    lv0 = _create_user("lv0user", "lv0user@example.test", level=0)
    lv1 = _create_user("lv1user", "lv1user@example.test", level=1)

    with pytest.raises(ValidationError):
        publish_topic(
            author_id=lv0.pk,
            node_id=node.pk,
            title="Blocked LOGIN",
            body_md="Body",
            read_permission=Topic.ReadPermission.LOGIN,
        )

    t_login = publish_topic(
        author_id=lv1.pk,
        node_id=node.pk,
        title="Allowed LOGIN",
        body_md="Secret LOGIN body",
        read_permission=Topic.ReadPermission.LOGIN,
    )
    assert t_login.read_permission == Topic.ReadPermission.LOGIN
    assert t_login.min_read_level == 0

    with pytest.raises(ValidationError):
        publish_topic(
            author_id=lv1.pk,
            node_id=node.pk,
            title="Too high level",
            body_md="Body",
            read_permission=Topic.ReadPermission.LEVEL,
            min_read_level=2,
        )


def test_protected_topics_hide_body_meta_excerpt_search_and_attachments():
    group = Group.objects.create(slug="sec-perm-g", name="隐私组")
    node = Node.objects.create(group=group, slug="sec-perm-n", name="隐私节点")
    admin = User.objects.create_superuser("permadmin", "permadmin@example.test", PASSWORD)
    author = _create_user("permauthor", "permauthor@example.test", level=3)
    lv1_viewer = _create_user("viewer1", "viewer1@example.test", level=1)
    lv2_viewer = _create_user("viewer2", "viewer2@example.test", level=2)
    mod_user = _create_user("permmod", "permmod@example.test", level=0)
    set_node_moderator(actor_id=admin.pk, user_id=mod_user.pk, node_id=node.pk, enabled=True)

    t_reply = publish_topic(
        author_id=author.pk,
        node_id=node.pk,
        title="Reply Gated Post",
        body_md="SUPER_SECRET_REPLY_ONLY_TOKEN",
        read_permission=Topic.ReadPermission.REPLY,
    )
    t_level = publish_topic(
        author_id=author.pk,
        node_id=node.pk,
        title="Level 2 Gated Post",
        body_md="SUPER_SECRET_LEVEL2_ONLY_TOKEN",
        read_permission=Topic.ReadPermission.LEVEL,
        min_read_level=2,
    )
    att_link = attach_image(
        user_id=author.pk,
        node_id=node.pk,
        topic_id=t_level.pk,
        reply_id=None,
        upload=_make_png(),
    )

    anon = Client()
    # Anonymous sees neither protected body nor home excerpt nor meta description nor search hit.
    home_html = anon.get(reverse("home")).content.decode("utf-8")
    assert "SUPER_SECRET_REPLY_ONLY_TOKEN" not in home_html
    assert "SUPER_SECRET_LEVEL2_ONLY_TOKEN" not in home_html

    detail_lvl = anon.get(reverse("topic-detail", args=[t_level.pk])).content.decode("utf-8")
    assert "SUPER_SECRET_LEVEL2_ONLY_TOKEN" not in detail_lvl
    assert "Lv.2+" in detail_lvl
    assert anon.get(reverse("attachment-image", args=[att_link.asset_id])).status_code == 404

    # Body-keyword blind probing via search must NOT match restricted topics.
    srch_secret = anon.get(reverse("search") + "?q=SUPER_SECRET_LEVEL2_ONLY_TOKEN").content.decode(
        "utf-8"
    )
    assert "Level 2 Gated Post" not in srch_secret
    srch_title = anon.get(reverse("search") + "?q=Level").content.decode("utf-8")
    assert "<mark>Level</mark>" in srch_title
    assert "2 Gated Post" in srch_title

    # Lv.1 viewer is blocked from Lv.2 post & attachment; Lv.2 and moderator can see both.
    c1 = Client()
    c1.force_login(lv1_viewer)
    assert "SUPER_SECRET_LEVEL2_ONLY_TOKEN" not in c1.get(
        reverse("topic-detail", args=[t_level.pk])
    ).content.decode("utf-8")
    assert c1.get(reverse("attachment-image", args=[att_link.asset_id])).status_code == 404

    # REPLY-gated post unlocks for viewer1 once viewer1 posts a reply.
    assert "SUPER_SECRET_REPLY_ONLY_TOKEN" not in c1.get(
        reverse("topic-detail", args=[t_reply.pk])
    ).content.decode("utf-8")
    publish_reply(
        author_id=lv1_viewer.pk, node_id=node.pk, topic_id=t_reply.pk, body_md="Unlock please"
    )
    assert "SUPER_SECRET_REPLY_ONLY_TOKEN" in c1.get(
        reverse("topic-detail", args=[t_reply.pk])
    ).content.decode("utf-8")

    c2 = Client()
    c2.force_login(lv2_viewer)
    assert "SUPER_SECRET_LEVEL2_ONLY_TOKEN" in c2.get(
        reverse("topic-detail", args=[t_level.pk])
    ).content.decode("utf-8")
    assert c2.get(reverse("attachment-image", args=[att_link.asset_id])).status_code == 200

    cm = Client()
    cm.force_login(mod_user)
    assert "SUPER_SECRET_LEVEL2_ONLY_TOKEN" in cm.get(
        reverse("topic-detail", args=[t_level.pk])
    ).content.decode("utf-8")
