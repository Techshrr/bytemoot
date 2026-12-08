import unicodedata
from uuid import uuid4

from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as DjangoUserManager
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import RegexValidator, URLValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils.crypto import salted_hmac


class UserManager(DjangoUserManager):
    @classmethod
    def normalize_email(cls, email):
        email = unicodedata.normalize("NFC", (email or "").strip()).casefold()
        local, separator, domain = email.rpartition("@")
        if separator:
            try:
                domain = domain.encode("idna").decode("ascii")
            except UnicodeError as exc:
                raise ValidationError("Invalid email domain.") from exc
            return f"{local}@{domain}"
        return email

    def create_user(self, username, email=None, password=None, **extra_fields):
        raise PermissionDenied("Ordinary accounts must be created through RegistrationService.")

    async def acreate_user(self, username, email=None, password=None, **extra_fields):
        raise PermissionDenied("Ordinary accounts must be created through RegistrationService.")

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        for flag in ("is_staff", "is_superuser", "is_active"):
            if extra_fields.get(flag, True) is not True:
                raise ValueError(f"Superuser must have {flag}=True.")
            extra_fields[flag] = True
        if extra_fields.get("status", "ACTIVE") != "ACTIVE":
            raise ValueError("Bootstrap superuser must be ACTIVE.")
        if extra_fields.get("created_via", "ADMIN") != "ADMIN":
            raise ValueError("Bootstrap superuser must use ADMIN origin.")
        extra_fields.update(status="ACTIVE", created_via="ADMIN")
        user = self.model(username=username, email=email, **extra_fields)
        user.set_password(password)
        user.full_clean()
        user.save(using=self._db)
        return user

    async def acreate_superuser(self, username, email=None, password=None, **extra_fields):
        from asgiref.sync import sync_to_async

        return await sync_to_async(self.create_superuser)(username, email, password, **extra_fields)


class User(AbstractUser):
    class Status(models.TextChoices):
        PENDING_VERIFICATION = "PENDING_VERIFICATION"
        ACTIVE = "ACTIVE"
        SUSPENDED = "SUSPENDED"
        CLOSED = "CLOSED"

    class Origin(models.TextChoices):
        EMAIL = "EMAIL"
        GOOGLE = "GOOGLE"
        GITHUB = "GITHUB"
        ADMIN = "ADMIN"

    username = models.CharField(
        max_length=24,
        unique=True,
        validators=[
            RegexValidator(r"\A[a-z0-9_]{3,24}\Z", "Use 3–24 lowercase ASCII letters, digits or _.")
        ],
    )
    email = models.EmailField(max_length=254)
    status = models.CharField(max_length=24, choices=Status, default=Status.PENDING_VERIFICATION)
    is_active = models.BooleanField(default=False)
    created_via = models.CharField(max_length=16, choices=Origin)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    session_revision = models.UUIDField(null=True, editable=False)

    objects = UserManager()

    def revoke_sessions(self):
        self.session_revision = uuid4()

    def _get_session_auth_hash(self, secret=None):
        base = super()._get_session_auth_hash(secret=secret)
        if self.session_revision is None:
            return base
        return salted_hmac(
            "bytemoot.accounts.session_revision", f"{base}:{self.session_revision}",
            secret=secret, algorithm="sha256",
        ).hexdigest()

    @classmethod
    def normalize_username(cls, username):
        return (username or "").strip().lower()

    def clean(self):
        super().clean()
        self.username = self.normalize_username(self.username)
        self.email = UserManager.normalize_email(self.email)

    def full_clean(self, *args, **kwargs):
        self.clean()
        return super().full_clean(*args, **kwargs)

    class Meta:
        db_table = "accounts_user"
        indexes = [models.Index(fields=["status", "-date_joined"], name="idx_user_status_created")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(status="ACTIVE", is_active=True)
                    | (~models.Q(status="ACTIVE") & models.Q(is_active=False))
                ),
                name="user_status_login_consistent",
            ),
            models.UniqueConstraint(Lower("email"), name="user_email_ci_unique"),
            models.CheckConstraint(
                condition=models.Q(username__regex=r"^[a-z0-9_]{3,24}$"),
                name="user_username_format",
            ),
            models.CheckConstraint(condition=~models.Q(email=""), name="user_email_nonempty"),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=["PENDING_VERIFICATION", "ACTIVE", "SUSPENDED", "CLOSED"]
                ),
                name="user_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(created_via__in=["EMAIL", "GOOGLE", "GITHUB", "ADMIN"]),
                name="user_origin_valid",
            ),
        ]


class SecurityEvent(models.Model):
    class Kind(models.TextChoices):
        LOGIN_SUCCEEDED = "LOGIN_SUCCEEDED"
        EMAIL_VERIFIED = "EMAIL_VERIFIED"
        PASSWORD_RESET = "PASSWORD_RESET"
        SOCIAL_LINKED = "SOCIAL_LINKED"
        SOCIAL_UNLINKED = "SOCIAL_UNLINKED"
        SESSIONS_REVOKED = "SESSIONS_REVOKED"

    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    kind = models.CharField(max_length=48, choices=Kind)
    ip_net_masked = models.CharField(max_length=80, null=True)
    ua_digest = models.CharField(max_length=64, null=True)
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "accounts_security_event"
        indexes = [
            models.Index(fields=["user", "-created_at"], name="idx_security_user_time"),
            models.Index(fields=["expires_at"], name="idx_security_expiry"),
        ]


class Profile(models.Model):
    user = models.OneToOneField(User, primary_key=True, on_delete=models.RESTRICT)
    display_name = models.CharField(max_length=40)
    bio = models.CharField(max_length=500, blank=True, default="")
    avatar_asset = models.ForeignKey(
        "media.Asset", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    avatar_seed = models.PositiveIntegerField(default=0, db_default=0)
    website_url = models.URLField(
        max_length=2048,
        blank=True,
        null=True,
        validators=[URLValidator(schemes=["http", "https"])],
    )
    timezone = models.CharField(max_length=64, default="UTC")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_profile"
        indexes = [models.Index(fields=["display_name"], name="idx_profile_display")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(avatar_seed__gte=0), name="profile_avatar_seed_nonneg"
            ),
        ]


class LoginCode(models.Model):
    user = models.ForeignKey(User, on_delete=models.RESTRICT, related_name="login_codes")
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.SmallIntegerField(default=0, db_default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "accounts_login_code"
        indexes = [
            models.Index(fields=["user", "-created_at"], name="idx_login_code_user_created"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(attempts__gte=0), name="login_code_attempts_nonneg"
            ),
        ]
