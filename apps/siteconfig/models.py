from django.conf import settings
from django.core.validators import URLValidator
from django.db import models


class RegistrationPolicy(models.Model):
    class Mode(models.TextChoices):
        OPEN = "OPEN"
        INVITE_ONLY = "INVITE_ONLY"
        CLOSED = "CLOSED"

    id = models.SmallIntegerField(primary_key=True, default=1)
    mode = models.CharField(max_length=16, choices=Mode, default=Mode.CLOSED)
    email_signup_enabled = models.BooleanField(default=True)
    google_signup_enabled = models.BooleanField(default=False)
    github_signup_enabled = models.BooleanField(default=False)
    version = models.BigIntegerField(default=1)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "siteconfig_registration_policy"
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="policy_singleton"),
            models.CheckConstraint(
                condition=models.Q(mode__in=["OPEN", "INVITE_ONLY", "CLOSED"]),
                name="policy_mode_valid",
            ),
        ]


class SiteSettings(models.Model):
    id = models.SmallIntegerField(primary_key=True, default=1)
    site_name = models.CharField(max_length=80, default="ByteMoot")
    site_description = models.CharField(max_length=200, default="技术讨论社区")
    site_keywords = models.CharField(max_length=240, blank=True, default="", db_default="")
    footer_notice = models.CharField(max_length=200, blank=True, default="", db_default="")
    legal_version = models.CharField(
        max_length=32, default="v1.0-draft", db_default="v1.0-draft"
    )
    default_locale = models.CharField(max_length=16, default="zh-hans")
    maintenance_mode = models.BooleanField(default=False)
    robots_indexing_enabled = models.BooleanField(default=False)
    version = models.BigIntegerField(default=1, db_default=1)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "siteconfig_site_settings"
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="site_singleton")]


class IntegrationConfig(models.Model):
    """Non-sensitive runtime configuration for external integrations (ADR-034)."""

    id = models.SmallIntegerField(primary_key=True, default=1)
    turnstile_enabled = models.BooleanField(default=False, db_default=False)
    turnstile_site_key = models.CharField(max_length=128, blank=True, default="", db_default="")
    turnstile_hostnames = models.CharField(max_length=500, blank=True, default="", db_default="")
    turnstile_gate_auth = models.BooleanField(default=True, db_default=True)
    turnstile_gate_low_level_trade = models.BooleanField(default=True, db_default=True)
    google_oauth_enabled = models.BooleanField(default=False, db_default=False)
    google_client_id = models.CharField(max_length=200, blank=True, default="", db_default="")
    github_oauth_enabled = models.BooleanField(default=False, db_default=False)
    github_client_id = models.CharField(max_length=200, blank=True, default="", db_default="")
    smtp_enabled = models.BooleanField(default=False, db_default=False)
    smtp_host = models.CharField(max_length=255, blank=True, default="", db_default="")
    smtp_port = models.PositiveIntegerField(default=587, db_default=587)
    smtp_user = models.CharField(max_length=255, blank=True, default="", db_default="")
    smtp_use_tls = models.BooleanField(default=True, db_default=True)
    smtp_use_ssl = models.BooleanField(default=False, db_default=False)
    smtp_from_email = models.CharField(max_length=254, blank=True, default="", db_default="")
    version = models.BigIntegerField(default=1, db_default=1)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "siteconfig_integration_config"
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="integration_singleton"),
            models.CheckConstraint(
                condition=models.Q(smtp_port__gte=1, smtp_port__lte=65535),
                name="integration_smtp_port_valid",
            ),
            models.CheckConstraint(
                condition=~models.Q(smtp_use_tls=True, smtp_use_ssl=True),
                name="integration_smtp_tls_ssl_mutex",
            ),
        ]


class ChangeLog(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    subject = models.CharField(max_length=64)
    old_values = models.JSONField(default=dict)
    new_values = models.JSONField(default=dict)
    reason = models.CharField(max_length=500)
    request_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "siteconfig_change_log"
        indexes = [
            models.Index(fields=["actor", "-created_at"], name="idx_change_actor_time"),
            models.Index(fields=["subject", "-created_at"], name="idx_change_subject_time"),
        ]


class CommunityDirectoryItem(models.Model):
    class Kind(models.TextChoices):
        FRIEND_LINK = "FRIEND_LINK", "友站链接"
        PARTNER = "PARTNER", "合作商家"
        PROMO = "PROMO", "推广合作"

    kind = models.CharField(max_length=16, choices=Kind, default=Kind.FRIEND_LINK)
    title = models.CharField(max_length=80)
    url = models.URLField(max_length=512, validators=[URLValidator(schemes=["http", "https"])])
    description = models.CharField(max_length=240, blank=True, default="", db_default="")
    badge_text = models.CharField(max_length=32, blank=True, default="", db_default="")
    sort_order = models.IntegerField(default=0, db_default=0)
    is_active = models.BooleanField(default=True, db_default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "siteconfig_directory_item"
        indexes = [
            models.Index(
                fields=["kind", "is_active", "sort_order", "id"],
                name="idx_directory_kind_active",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=["FRIEND_LINK", "PARTNER", "PROMO"]),
                name="directory_kind_valid",
            ),
        ]


class SiteAnnouncement(models.Model):
    class Level(models.TextChoices):
        INFO = "INFO", "公告"
        EVENT = "EVENT", "活动"
        WARNING = "WARNING", "维护"

    title = models.CharField(max_length=120)
    body_md = models.TextField()
    level = models.CharField(
        max_length=16, choices=Level, default=Level.INFO, db_default=Level.INFO
    )
    show_banner = models.BooleanField(default=True, db_default=True)
    show_modal = models.BooleanField(default=True, db_default=True)
    is_active = models.BooleanField(default=True, db_default=True)
    version = models.PositiveIntegerField(default=1, db_default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "siteconfig_announcement"
        indexes = [
            models.Index(
                fields=["is_active", "-updated_at", "-id"],
                name="idx_announcement_active",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(level__in=["INFO", "EVENT", "WARNING"]),
                name="announcement_level_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1),
                name="announcement_version_positive",
            ),
        ]
