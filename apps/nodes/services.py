"""Audited node group and node configuration services."""

from __future__ import annotations

import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction

from apps.accounts.models import User
from apps.nodes.models import SLUG_PATTERN, Group, Node, NodeSlugAlias
from apps.siteconfig.models import ChangeLog


def _require_superuser(actor_id: int) -> User:
    actor = (
        User.objects.select_for_update()
        .filter(pk=actor_id, is_active=True, is_superuser=True, status=User.Status.ACTIVE)
        .first()
    )
    if actor is None:
        raise PermissionDenied("需要有效超级管理员。")
    return actor


@transaction.atomic
def save_node_group(
    *,
    actor_id: int,
    slug: str,
    name: str,
    status: str,
    sort_order: int,
    reason: str,
) -> Group:
    actor = _require_superuser(actor_id)
    clean_slug = (slug or "").strip().lower()
    clean_name = (name or "").strip()
    clean_reason = (reason or "").strip()
    if not re.fullmatch(SLUG_PATTERN, clean_slug) or not clean_name:
        raise ValidationError("请填写合法的节点分组 slug 与名称。")
    if status not in Group.Status.values:
        raise ValidationError("无效的分组状态。")
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的变更说明。")

    existing = Group.objects.select_for_update().filter(slug=clean_slug).first()
    old_vals = (
        {"name": existing.name, "status": existing.status, "sort_order": existing.sort_order}
        if existing
        else {}
    )
    if existing:
        existing.name = clean_name
        existing.status = status
        existing.sort_order = sort_order
        existing.full_clean()
        existing.save(update_fields=["name", "status", "sort_order", "updated_at"])
        group = existing
    else:
        group = Group(slug=clean_slug, name=clean_name, status=status, sort_order=sort_order)
        group.full_clean()
        group.save()

    ChangeLog.objects.create(
        actor=actor,
        subject="node_group",
        old_values=old_vals,
        new_values={
            "slug": group.slug,
            "name": group.name,
            "status": group.status,
            "sort_order": group.sort_order,
        },
        reason=clean_reason,
    )
    return group


@transaction.atomic
def save_node(
    *,
    actor_id: int,
    slug: str,
    group_id: int,
    name: str,
    description: str,
    status: str,
    sort_order: int,
    reason: str,
    new_slug: str = "",
) -> Node:
    actor = _require_superuser(actor_id)
    clean_slug = (slug or "").strip().lower()
    clean_new_slug = (new_slug or "").strip().lower()
    clean_name = (name or "").strip()
    clean_reason = (reason or "").strip()
    if not re.fullmatch(SLUG_PATTERN, clean_slug) or not clean_name:
        raise ValidationError("请填写合法的节点 slug 与名称。")
    if clean_new_slug and not re.fullmatch(SLUG_PATTERN, clean_new_slug):
        raise ValidationError("新 slug 格式不合法。")
    if status not in Node.Status.values:
        raise ValidationError("无效的节点状态。")
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的变更说明。")
    group = Group.objects.filter(pk=group_id).first()
    if group is None:
        raise ValidationError("所属节点分组不存在。")

    with connection.cursor() as cursor:
        cursor.execute("LOCK TABLE nodes_node_slug_alias IN SHARE ROW EXCLUSIVE MODE")

    existing = Node.objects.select_for_update().filter(slug=clean_slug).first()
    target_slug = clean_new_slug or clean_slug
    if NodeSlugAlias.objects.filter(pk=target_slug).exists():
        raise ValidationError("目标 slug 已被历史别名占用。")

    old_vals = {}
    if existing:
        old_vals = {
            "slug": existing.slug,
            "group_id": existing.group_id,
            "name": existing.name,
            "status": existing.status,
            "sort_order": existing.sort_order,
        }
        if clean_new_slug and clean_new_slug != existing.slug:
            NodeSlugAlias.objects.get_or_create(pk=existing.slug, defaults={"node": existing})
            existing.slug = clean_new_slug
        existing.group = group
        existing.name = clean_name
        existing.description = (description or "").strip()
        existing.status = status
        existing.sort_order = sort_order
        try:
            existing.full_clean()
            existing.save()
        except IntegrityError as exc:
            raise ValidationError("节点保存失败，slug 可能冲突。") from exc
        node = existing
    else:
        if clean_new_slug:
            raise ValidationError("新建节点不可同时指定 rename_to。")
        node = Node(
            slug=clean_slug,
            group=group,
            name=clean_name,
            description=(description or "").strip(),
            status=status,
            sort_order=sort_order,
        )
        node.full_clean()
        node.save()

    ChangeLog.objects.create(
        actor=actor,
        subject="node",
        old_values=old_vals,
        new_values={
            "slug": node.slug,
            "group_id": node.group_id,
            "name": node.name,
            "status": node.status,
            "sort_order": node.sort_order,
        },
        reason=clean_reason,
    )
    return node
