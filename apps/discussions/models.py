from django.conf import settings
from django.db import models
from django.utils import timezone


class Topic(models.Model):
    class Status(models.TextChoices):
        PUBLISHED = "PUBLISHED"
        HIDDEN = "HIDDEN"
        DELETED = "DELETED"

    class Kind(models.TextChoices):
        DISCUSSION = "DISCUSSION", "讨论"
        BENCHMARK = "BENCHMARK", "测评/跑分"
        ROUTE = "ROUTE", "线路/探针"
        GUIDE = "GUIDE", "教程"
        HELP = "HELP", "求助"
        TRADE_SELL = "TRADE_SELL", "出售"
        TRADE_BUY = "TRADE_BUY", "求购"
        TRADE_GROUP = "TRADE_GROUP", "拼车"
        PROMO = "PROMO", "推广"
        LOTTERY = "LOTTERY", "抽奖"

    class ResolutionStatus(models.TextChoices):
        OPEN = "OPEN", "进行中"
        IN_PROGRESS = "IN_PROGRESS", "交易中"
        COMPLETED = "COMPLETED", "已成交"
        SOLVED = "SOLVED", "已解决"

    class ReadPermission(models.TextChoices):
        PUBLIC = "PUBLIC", "公开可见"
        LOGIN = "LOGIN", "登录可见"
        REPLY = "REPLY", "回复后可见"
        LEVEL = "LEVEL", "指定等级可见"

    node = models.ForeignKey("nodes.Node", on_delete=models.RESTRICT, related_name="topics")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    title = models.CharField(max_length=180)
    body_md = models.TextField()
    kind = models.CharField(
        max_length=16,
        choices=Kind,
        default=Kind.DISCUSSION,
        db_default=Kind.DISCUSSION,
    )
    resolution_status = models.CharField(
        max_length=16,
        choices=ResolutionStatus,
        default=ResolutionStatus.OPEN,
        db_default=ResolutionStatus.OPEN,
    )
    read_permission = models.CharField(
        max_length=16,
        choices=ReadPermission,
        default=ReadPermission.PUBLIC,
        db_default=ReadPermission.PUBLIC,
    )
    min_read_level = models.SmallIntegerField(default=0, db_default=0)
    status = models.CharField(max_length=16, choices=Status, default=Status.PUBLISHED)
    is_locked = models.BooleanField(default=False)
    is_pinned = models.BooleanField(default=False)
    reply_count = models.PositiveIntegerField(default=0)
    next_floor_no = models.PositiveBigIntegerField(default=1)
    last_activity_at = models.DateTimeField(default=timezone.now)
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "discussions_topic"
        indexes = [
            models.Index(
                fields=["node", "status", "-last_activity_at", "-id"], name="idx_topics_node_active"
            ),
            models.Index(fields=["status", "-last_activity_at", "-id"], name="idx_topics_global"),
            models.Index(
                fields=["-is_pinned", "-last_activity_at", "-id"],
                condition=models.Q(status="PUBLISHED"),
                name="idx_topics_public_feed",
            ),
            models.Index(
                fields=["kind", "-is_pinned", "-last_activity_at", "-id"],
                condition=models.Q(status="PUBLISHED"),
                name="idx_topics_kind_feed",
            ),
            models.Index(fields=["author", "-created_at"], name="idx_topics_author"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(next_floor_no__gte=1), name="topic_floor_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1), name="topic_version_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["PUBLISHED", "HIDDEN", "DELETED"]),
                name="topic_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=[
                        "DISCUSSION",
                        "BENCHMARK",
                        "ROUTE",
                        "GUIDE",
                        "HELP",
                        "TRADE_SELL",
                        "TRADE_BUY",
                        "TRADE_GROUP",
                        "PROMO",
                        "LOTTERY",
                    ]
                ),
                name="topic_kind_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    resolution_status__in=["OPEN", "IN_PROGRESS", "COMPLETED", "SOLVED"]
                ),
                name="topic_resolution_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(read_permission__in=["PUBLIC", "LOGIN", "REPLY", "LEVEL"]),
                name="topic_read_permission_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(min_read_level__gte=0, min_read_level__lte=6),
                name="topic_min_read_level_range",
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(read_permission="LEVEL") & models.Q(min_read_level__gte=1))
                    | (~models.Q(read_permission="LEVEL") & models.Q(min_read_level=0))
                ),
                name="topic_min_read_level_consistent",
            ),
        ]


class Reply(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.RESTRICT, related_name="replies")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    reply_to = models.ForeignKey("self", on_delete=models.RESTRICT, null=True, blank=True)
    floor_no = models.PositiveBigIntegerField()
    body_md = models.TextField()
    status = models.CharField(max_length=16, choices=Topic.Status, default=Topic.Status.PUBLISHED)
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "discussions_reply"
        indexes = [models.Index(fields=["author", "-created_at"], name="idx_reply_author")]
        constraints = [
            models.UniqueConstraint(fields=["topic", "floor_no"], name="reply_unique_floor"),
            models.CheckConstraint(condition=models.Q(floor_no__gte=1), name="reply_floor_valid"),
            models.CheckConstraint(condition=models.Q(version__gte=1), name="reply_version_valid"),
            models.CheckConstraint(
                condition=models.Q(status__in=Topic.Status.values), name="reply_status_valid"
            ),
        ]


class Revision(models.Model):
    editor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    version = models.PositiveIntegerField()
    body_md = models.TextField()
    reason = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class TopicRevision(Revision):
    topic = models.ForeignKey(Topic, on_delete=models.RESTRICT)
    title = models.CharField(max_length=180)

    class Meta:
        db_table = "discussions_topic_revision"
        constraints = [
            models.UniqueConstraint(fields=["topic", "version"], name="unique_topic_revision"),
        ]
        indexes = [models.Index(fields=["topic", "-version"], name="idx_topic_revision")]


class ReplyRevision(Revision):
    reply = models.ForeignKey(Reply, on_delete=models.RESTRICT)

    class Meta:
        db_table = "discussions_reply_revision"
        constraints = [
            models.UniqueConstraint(fields=["reply", "version"], name="unique_reply_revision"),
        ]
        indexes = [models.Index(fields=["reply", "-version"], name="idx_reply_revision")]
