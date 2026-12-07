from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.discussions.models import Reply, Topic
from apps.discussions.selectors import public_topics
from apps.discussions.services import refresh_reply_summary
from apps.nodes.models import Node
from apps.notifications.models import OutboxEvent

from .models import Action, Report, RoleGrant
from .permissions import accessible_reports, can_moderate_node

TOPIC_CONTROLS = {
    "LOCK_TOPIC": ("is_locked", True),
    "UNLOCK_TOPIC": ("is_locked", False),
    "PIN_TOPIC": ("is_pinned", True),
    "UNPIN_TOPIC": ("is_pinned", False),
}


@transaction.atomic
def control_topic(*, actor_id, topic_id, action, reason):
    actor = User.objects.select_for_update().filter(pk=actor_id, is_active=True).first()
    if actor is None:
        raise PermissionDenied()
    reason = reason.strip()
    if action not in TOPIC_CONTROLS or not reason or len(reason) > 1000:
        raise ValidationError("Invalid moderation control.")
    topic = Topic.objects.select_for_update().filter(pk=topic_id).first()
    if (
        topic is None
        or topic.status != Topic.Status.PUBLISHED
        or not can_moderate_node(actor, topic.node_id, lock=True)
    ):
        raise PermissionDenied()
    field, value = TOPIC_CONTROLS[action]
    if getattr(topic, field) == value:
        return
    setattr(topic, field, value)
    topic.save(update_fields=[field, "updated_at"])
    Action.objects.create(actor=actor, topic=topic, action=action, reason=reason)


def submit_report(*, reporter_id, topic_id, reply_id, category, reason):
    reason = reason.strip()
    if not reason or len(reason) > 2000 or category not in Report.Category.values:
        raise ValidationError("Invalid report.")
    if not User.objects.filter(pk=reporter_id, is_active=True).exists():
        raise PermissionDenied()
    topics = public_topics().filter(pk=topic_id)
    if reply_id is None and topics.exists():
        target = {"topic_id": topic_id}
    elif (
        reply_id is not None
        and Reply.objects.filter(
            pk=reply_id,
            topic__in=topics,
            status=Topic.Status.PUBLISHED,
        ).exists()
    ):
        target = {"reply_id": reply_id}
    else:
        raise PermissionDenied()
    return Report.objects.create(
        reporter_id=reporter_id, category=category, reason=reason, **target
    )


class ReportAlreadyClosed(Exception):
    pass


@transaction.atomic
def restore_report_target(*, actor_id, report_id, reason):
    actor = User.objects.select_for_update().filter(pk=actor_id, is_active=True).first()
    if actor is None:
        raise PermissionDenied()
    reason = reason.strip()
    if not reason or len(reason) > 1000:
        raise ValidationError("A restoration reason is required.")
    report = Report.objects.select_for_update().get(pk=report_id)
    if not accessible_reports(actor, lock_grants=True).filter(pk=report.pk).exists():
        raise PermissionDenied()
    if report.status != Report.Status.RESOLVED or not (report.topic_id or report.reply_id):
        raise ValidationError("This report has no restorable content.")
    if report.topic_id:
        topic = Topic.objects.select_for_update().get(pk=report.topic_id)
        post, target, hide_kind = topic, {"topic": topic}, "HIDE_TOPIC"
    else:
        topic_id = Reply.objects.values_list("topic_id", flat=True).get(pk=report.reply_id)
        topic = Topic.objects.select_for_update().get(pk=topic_id)
        post = Reply.objects.select_for_update().get(pk=report.reply_id)
        target, hide_kind = {"reply": post}, "HIDE_REPLY"
    latest = (
        Action.objects.filter(
            **target,
            action__in=[hide_kind, "RESTORE"],
        )
        .order_by("-pk")
        .first()
    )
    if (
        post.status != Topic.Status.HIDDEN
        or latest is None
        or latest.report_id != report.pk
        or latest.action != hide_kind
    ):
        raise ValidationError("The latest hide decision cannot be restored from this report.")
    post.status = Topic.Status.PUBLISHED
    if report.topic_id:
        topic.save(update_fields=["status", "updated_at"])
    else:
        post.save(update_fields=["status"])
        refresh_reply_summary(topic)
    Action.objects.create(actor=actor, report=report, action="RESTORE", reason=reason, **target)


@transaction.atomic
def set_node_moderator(*, actor_id, user_id, node_id, enabled):
    users = {
        user.pk: user
        for user in User.objects.select_for_update()
        .filter(
            pk__in=[actor_id, user_id],
        )
        .order_by("pk")
    }
    actor, target = users.get(actor_id), users.get(user_id)
    if actor is None or not actor.is_active or not actor.is_superuser or actor_id == user_id:
        raise PermissionDenied()
    if target is None or not Node.objects.filter(pk=node_id).exists():
        raise ValidationError("Invalid user or node.")
    scope = {"user_id": user_id, "node_id": node_id, "scope_type": "NODE", "role": "MODERATOR"}
    if enabled:
        if not target.is_active:
            raise ValidationError("The moderator must have an active account.")
        RoleGrant.objects.get_or_create(
            **scope,
            revoked_at=None,
            defaults={"granted_by": actor},
        )
    else:
        RoleGrant.objects.filter(**scope, revoked_at__isnull=True).update(revoked_at=timezone.now())


@transaction.atomic
def review_report(*, actor_id, report_id, decision, reason):
    actor = User.objects.select_for_update().filter(pk=actor_id, is_active=True).first()
    if actor is None:
        raise PermissionDenied()
    reason = reason.strip()
    if not reason or len(reason) > 1000 or decision not in {"hide", "reject"}:
        raise ValidationError("Invalid decision.")
    report = Report.objects.select_for_update().get(pk=report_id)
    if not accessible_reports(actor, lock_grants=True).filter(pk=report.pk).exists():
        raise PermissionDenied()
    if report.status not in {Report.Status.OPEN, Report.Status.TRIAGED}:
        raise ReportAlreadyClosed()
    target = {
        "topic_id": report.topic_id,
        "reply_id": report.reply_id,
        "affected_user_id": report.user_id,
    }
    action = "REJECT_REPORT"
    hidden_author_id = None
    hidden_kind = None
    if decision == "hide":
        if report.topic_id:
            topic = Topic.objects.select_for_update().get(pk=report.topic_id)
            if topic.status == Topic.Status.PUBLISHED:
                topic.status = Topic.Status.HIDDEN
                topic.save(update_fields=["status", "updated_at"])
                hidden_author_id, hidden_kind = topic.author_id, "topic"
            action = "HIDE_TOPIC"
        elif report.reply_id:
            reply_topic_id = Reply.objects.values_list("topic_id", flat=True).get(
                pk=report.reply_id
            )
            topic = Topic.objects.select_for_update().get(pk=reply_topic_id)
            reply = Reply.objects.select_for_update().get(pk=report.reply_id)
            if reply.status == Topic.Status.PUBLISHED:
                reply.status = Topic.Status.HIDDEN
                reply.save(update_fields=["status"])
                refresh_reply_summary(topic)
                hidden_author_id, hidden_kind = reply.author_id, "reply"
            action = "HIDE_REPLY"
        else:
            raise ValidationError("This report cannot hide content.")
    report.status = Report.Status.RESOLVED if decision == "hide" else Report.Status.REJECTED
    report.resolved_at = timezone.now()
    report.save(update_fields=["status", "resolved_at"])
    mod_action = Action.objects.create(
        actor_id=actor_id, report=report, action=action, reason=reason, **target,
    )
    if hidden_author_id is not None and hidden_kind is not None:
        OutboxEvent.objects.create(
            event_type="moderation.content_hidden.v1",
            aggregate_type="moderation_action",
            aggregate_id=mod_action.pk,
            payload={"author_id": hidden_author_id, "target_kind": hidden_kind},
            idempotency_key=f"moderation-hidden:{mod_action.pk}",
        )


@transaction.atomic
def admin_set_site_role(*, actor_id: int, user_id: int, role: str, enabled: bool, reason: str):
    """Grant or revoke SITE-level ADMIN or MODERATOR role with audit."""
    from apps.siteconfig.models import ChangeLog

    users = {
        u.pk: u
        for u in User.objects.select_for_update()
        .filter(pk__in=[actor_id, user_id])
        .order_by("pk")
    }
    actor, target = users.get(actor_id), users.get(user_id)
    if actor is None or not actor.is_active or not actor.is_superuser or actor_id == user_id:
        raise PermissionDenied("仅其他超级管理员可调整站级角色。")
    clean_reason = (reason or "").strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的授权说明。")
    if target is None or role not in (RoleGrant.Role.ADMIN, RoleGrant.Role.MODERATOR):
        raise ValidationError("无效的账户或角色类型。")
    scope = {"user_id": user_id, "node_id": None, "scope_type": "SITE", "role": role}
    if enabled:
        if not target.is_active:
            raise ValidationError("被授权账号必须处于激活状态。")
        RoleGrant.objects.get_or_create(
            **scope, revoked_at=None, defaults={"granted_by": actor}
        )
    else:
        RoleGrant.objects.filter(**scope, revoked_at__isnull=True).update(
            revoked_at=timezone.now()
        )
    ChangeLog.objects.create(
        actor=actor,
        subject="site_role_grant",
        old_values={"user_id": user_id, "role": role},
        new_values={"user_id": user_id, "role": role, "enabled": bool(enabled)},
        reason=clean_reason,
    )


@transaction.atomic
def admin_set_topic_visibility(*, actor_id: int, topic_id: int, visible: bool, reason: str):
    """Hide or restore a topic with Action + ChangeLog audit and optional author notice."""
    from apps.siteconfig.models import ChangeLog

    actor = User.objects.select_for_update().filter(
        pk=actor_id, is_active=True, is_superuser=True
    ).first()
    if actor is None:
        raise PermissionDenied()
    clean_reason = (reason or "").strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的操作说明。")
    topic = Topic.objects.select_for_update().filter(pk=topic_id).first()
    if topic is None:
        raise ValidationError("主题不存在。")
    target_status = Topic.Status.PUBLISHED if visible else Topic.Status.HIDDEN
    if topic.status == target_status:
        return topic
    old_status = topic.status
    topic.status = target_status
    topic.save(update_fields=["status", "updated_at"])
    act_kind = "RESTORE" if visible else "HIDE_TOPIC"
    mod_act = Action.objects.create(
        actor=actor,
        topic=topic,
        affected_user_id=topic.author_id,
        action=act_kind,
        reason=clean_reason,
    )
    if not visible:
        OutboxEvent.objects.create(
            event_type="moderation.content_hidden.v1",
            aggregate_type="moderation_action",
            aggregate_id=mod_act.pk,
            payload={"author_id": topic.author_id, "target_kind": "topic"},
            idempotency_key=f"moderation-hidden:{mod_act.pk}",
        )
    ChangeLog.objects.create(
        actor=actor,
        subject="topic_visibility",
        old_values={"topic_id": topic.pk, "status": old_status},
        new_values={"topic_id": topic.pk, "status": target_status},
        reason=clean_reason,
    )
    return topic


@transaction.atomic
def admin_move_topic_node(*, actor_id: int, topic_id: int, target_node_id: int, reason: str):
    """Move topic to another active node with ChangeLog audit."""
    from apps.siteconfig.models import ChangeLog

    actor = User.objects.select_for_update().filter(
        pk=actor_id, is_active=True, is_superuser=True
    ).first()
    if actor is None:
        raise PermissionDenied()
    clean_reason = (reason or "").strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的移版原因。")
    topic = Topic.objects.select_for_update().filter(pk=topic_id).first()
    node = Node.objects.filter(pk=target_node_id).first()
    if topic is None or node is None:
        raise ValidationError("主题或目标节点不存在。")
    if topic.node_id == node.pk:
        return topic
    old_node_id = topic.node_id
    topic.node = node
    topic.save(update_fields=["node", "updated_at"])
    ChangeLog.objects.create(
        actor=actor,
        subject="topic_move_node",
        old_values={"topic_id": topic.pk, "node_id": old_node_id},
        new_values={"topic_id": topic.pk, "node_id": node.pk},
        reason=clean_reason,
    )
    return topic


@transaction.atomic
def admin_set_reply_visibility(*, actor_id: int, reply_id: int, visible: bool, reason: str):
    """Hide or restore a reply and keep topic reply summary consistent."""
    from apps.siteconfig.models import ChangeLog

    actor = User.objects.select_for_update().filter(
        pk=actor_id, is_active=True, is_superuser=True
    ).first()
    if actor is None:
        raise PermissionDenied()
    clean_reason = (reason or "").strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ValidationError("请填写 1 至 500 字的操作说明。")
    reply = Reply.objects.select_for_update().filter(pk=reply_id).first()
    if reply is None:
        raise ValidationError("回复不存在。")
    topic = Topic.objects.select_for_update().get(pk=reply.topic_id)
    target_status = Topic.Status.PUBLISHED if visible else Topic.Status.HIDDEN
    if reply.status == target_status:
        return reply
    old_status = reply.status
    reply.status = target_status
    reply.save(update_fields=["status"])
    refresh_reply_summary(topic)
    act_kind = "RESTORE" if visible else "HIDE_REPLY"
    mod_act = Action.objects.create(
        actor=actor,
        reply=reply,
        affected_user_id=reply.author_id,
        action=act_kind,
        reason=clean_reason,
    )
    if not visible:
        OutboxEvent.objects.create(
            event_type="moderation.content_hidden.v1",
            aggregate_type="moderation_action",
            aggregate_id=mod_act.pk,
            payload={"author_id": reply.author_id, "target_kind": "reply"},
            idempotency_key=f"moderation-hidden:{mod_act.pk}",
        )
    ChangeLog.objects.create(
        actor=actor,
        subject="reply_visibility",
        old_values={"reply_id": reply.pk, "status": old_status},
        new_values={"reply_id": reply.pk, "status": target_status},
        reason=clean_reason,
    )
    return reply
