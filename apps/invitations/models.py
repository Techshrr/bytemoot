from django.conf import settings
from django.db import models


class Invitation(models.Model):
    class State(models.TextChoices):
        ACTIVE = "ACTIVE"
        REVOKED = "REVOKED"

    code_digest = models.CharField(max_length=64, unique=True)
    code_key_version = models.SmallIntegerField(default=1)
    issuer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.RESTRICT, related_name="issued_invitations"
    )
    max_uses = models.IntegerField(default=1)
    uses = models.IntegerField(default=0)
    bound_email_digest = models.CharField(max_length=64, null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    note = models.CharField(max_length=160, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "invitations_invitation"
        indexes = [models.Index(fields=["state", "expires_at"], name="idx_invite_active")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_uses__gt=0), name="invite_positive_limit"
            ),
            models.CheckConstraint(
                condition=models.Q(uses__gte=0, uses__lte=models.F("max_uses")),
                name="invite_usage_bounds",
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=["ACTIVE", "REVOKED"]), name="invite_state_valid"
            ),
        ]


class Redemption(models.Model):
    class Channel(models.TextChoices):
        EMAIL = "EMAIL"
        GOOGLE = "GOOGLE"
        GITHUB = "GITHUB"

    invitation = models.ForeignKey(
        Invitation, on_delete=models.RESTRICT, related_name="redemptions"
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.RESTRICT, related_name="invitation_redemption"
    )
    channel = models.CharField(max_length=16, choices=Channel)
    redeemed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "invitations_redemption"
        indexes = [
            models.Index(fields=["invitation", "redeemed_at"], name="idx_redemption_invitation")
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(channel__in=["EMAIL", "GOOGLE", "GITHUB"]),
                name="redemption_channel_valid",
            )
        ]
