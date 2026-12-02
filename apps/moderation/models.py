from django.conf import settings
from django.db import models


class Report(models.Model):
    class Category(models.TextChoices):
        SPAM = "SPAM", "垃圾信息"
        ABUSE = "ABUSE", "滥用"
        ILLEGAL = "ILLEGAL", "违法内容"
        OTHER = "OTHER", "其他"

    class Status(models.TextChoices):
        OPEN = "OPEN"
        TRIAGED = "TRIAGED"
        RESOLVED = "RESOLVED"
        REJECTED = "REJECTED"

    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    topic = models.ForeignKey("discussions.Topic", on_delete=models.RESTRICT, null=True)
    reply = models.ForeignKey("discussions.Reply", on_delete=models.RESTRICT, null=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        null=True,
        related_name="+",
    )
    category = models.CharField(max_length=32, choices=Category, default=Category.OTHER)
    reason = models.CharField(max_length=2000)
    status = models.CharField(max_length=16, choices=Status, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "moderation_report"
        indexes = [
            models.Index(fields=["status", "created_at"], name="idx_report_status_time"),
            models.Index(fields=["reporter", "-created_at"], name="idx_report_reporter"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(topic__isnull=False, reply__isnull=True, user__isnull=True)
                    | models.Q(topic__isnull=True, reply__isnull=False, user__isnull=True)
                    | models.Q(topic__isnull=True, reply__isnull=True, user__isnull=False)
                ),
                name="report_one_target",
            ),
        ]


class RoleGrant(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    role = models.CharField(
        max_length=24,
        choices=[("MODERATOR", "Moderator"), ("ADMIN", "Admin")],
        default="MODERATOR",
    )
    scope_type = models.CharField(
        max_length=8,
        choices=[("SITE", "Site"), ("NODE", "Node")],
        default="SITE",
    )
    node = models.ForeignKey("nodes.Node", on_delete=models.RESTRICT, null=True)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "moderation_role_grant"
        indexes = [models.Index(fields=["user", "revoked_at"], name="idx_role_user_active")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(scope_type="SITE", node__isnull=True)
                    | models.Q(scope_type="NODE", node__isnull=False)
                ),
                name="role_grant_scope_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=["MODERATOR", "ADMIN"]),
                name="role_grant_role_valid",
            ),
            models.UniqueConstraint(
                fields=["user", "role", "scope_type", "node"],
                nulls_distinct=False,
                condition=models.Q(revoked_at__isnull=True),
                name="unique_active_role_grant",
            ),
        ]


class Action(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    affected_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        null=True,
        related_name="+",
    )
    topic = models.ForeignKey("discussions.Topic", on_delete=models.RESTRICT, null=True)
    reply = models.ForeignKey("discussions.Reply", on_delete=models.RESTRICT, null=True)
    report = models.ForeignKey(Report, on_delete=models.RESTRICT, null=True)
    action = models.CharField(max_length=32)
    reason = models.CharField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "moderation_action"
        indexes = [models.Index(fields=["actor", "-created_at"], name="idx_moderation_actor")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(topic__isnull=False, reply__isnull=True, affected_user__isnull=True)
                    | models.Q(topic__isnull=True, reply__isnull=False, affected_user__isnull=True)
                    | models.Q(topic__isnull=True, reply__isnull=True, affected_user__isnull=False)
                ),
                name="moderation_action_one_target",
            ),
        ]
