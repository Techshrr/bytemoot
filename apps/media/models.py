from django.conf import settings
from django.db import models


class Asset(models.Model):
    class Purpose(models.TextChoices):
        AVATAR = "AVATAR"
        ATTACHMENT = "ATTACHMENT"

    class Status(models.TextChoices):
        PENDING = "PENDING"
        ACTIVE = "ACTIVE"
        REJECTED = "REJECTED"
        DELETED = "DELETED"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    purpose = models.CharField(max_length=24, choices=Purpose, default=Purpose.ATTACHMENT)
    storage_key = models.CharField(max_length=512, unique=True)
    mime_type = models.CharField(max_length=128)
    size_bytes = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    width = models.PositiveIntegerField(null=True)
    height = models.PositiveIntegerField(null=True)
    status = models.CharField(max_length=16, choices=Status, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    deleted_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "media_asset"
        indexes = [models.Index(fields=["owner", "-created_at"], name="idx_media_owner_created")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(size_bytes__gt=0), name="asset_size_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(purpose__in=["AVATAR", "ATTACHMENT"]),
                name="asset_purpose_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["PENDING", "ACTIVE", "REJECTED", "DELETED"]),
                name="asset_status_valid",
            ),
        ]


class AttachmentLink(models.Model):
    asset = models.OneToOneField(Asset, on_delete=models.RESTRICT)
    topic = models.ForeignKey(
        "discussions.Topic",
        on_delete=models.RESTRICT,
        null=True,
        related_name="attachments",
        db_index=False,
    )
    reply = models.ForeignKey(
        "discussions.Reply",
        on_delete=models.RESTRICT,
        null=True,
        related_name="attachments",
        db_index=False,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "media_attachment_link"
        indexes = [
            models.Index(fields=["topic"], name="idx_asset_target_topic"),
            models.Index(fields=["reply"], name="idx_asset_target_reply"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(topic__isnull=False, reply__isnull=True)
                    | models.Q(topic__isnull=True, reply__isnull=False)
                ),
                name="attachment_one_target",
            ),
        ]
