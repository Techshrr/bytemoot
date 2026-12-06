"""One-time 6-digit email login code for existing active accounts (never auto-creates accounts)."""

from __future__ import annotations

import secrets
from datetime import timedelta

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from apps.notifications.models import OutboxEvent

from .models import LoginCode, SecurityEvent, User
from .security_events import record_security_event

CODE_HASH_SALT = "bytemoot.accounts.login-code.v1"
OUTBOX_TOKEN_SALT = "bytemoot.accounts.login-code.outbox.v1"
CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5


class LoginCodeError(Exception):
    """Invalid, expired, exhausted, or mismatched email login code."""


def _hash_code(user_id: int, code: str) -> str:
    return salted_hmac(f"{CODE_HASH_SALT}:{user_id}", code, algorithm="sha256").hexdigest()


@sensitive_variables()
@transaction.atomic
def request_login_code(email: str) -> bool:
    """Queue a 6-digit login code for an already-active user. Never creates accounts."""
    try:
        normalized = User.objects.normalize_email(email)
    except ValidationError:
        return False
    user = (
        User.objects.select_for_update()
        .filter(email=normalized, status=User.Status.ACTIVE, is_active=True)
        .first()
    )
    if user is None:
        # Equalize work slightly and do not leak whether email exists.
        salted_hmac(CODE_HASH_SALT, normalized or "missing", algorithm="sha256").hexdigest()
        return False

    now = timezone.now()
    LoginCode.objects.filter(user=user, consumed_at__isnull=True).update(consumed_at=now)
    raw_code = f"{secrets.randbelow(1_000_000):06d}"
    LoginCode.objects.create(
        user=user,
        code_hash=_hash_code(user.pk, raw_code),
        expires_at=now + CODE_TTL,
    )
    sealed = signing.dumps({"u": user.pk, "c": raw_code}, salt=OUTBOX_TOKEN_SALT)
    OutboxEvent.objects.create(
        event_type="account.login_code_requested.v1",
        aggregate_type="user",
        aggregate_id=user.pk,
        payload={"recipient": user.email, "sealed": sealed},
        idempotency_key=f"login-code:{user.pk}:{now.timestamp():.6f}:{secrets.token_hex(4)}",
    )
    return True


def unseal_login_code_payload(payload: dict) -> tuple[str, str] | None:
    recipient = payload.get("recipient", "")
    sealed = payload.get("sealed", "")
    if not recipient or not sealed:
        return None
    try:
        data = signing.loads(sealed, salt=OUTBOX_TOKEN_SALT, max_age=int(CODE_TTL.total_seconds()))
    except signing.BadSignature:
        return None
    code = data.get("c", "")
    if not isinstance(code, str) or len(code) != 6:
        return None
    return recipient, code


@sensitive_variables()
def verify_login_code(email: str, code: str, *, address: str | None = None) -> User:
    clean_code = (code or "").strip()
    if len(clean_code) != 6 or not clean_code.isdigit():
        raise LoginCodeError("验证码格式不正确，请输入 6 位数字。")
    try:
        normalized = User.objects.normalize_email(email)
    except ValidationError:
        raise LoginCodeError("验证码无效或已过期。") from None

    error_message: str | None = None
    verified_user: User | None = None
    with transaction.atomic():
        user = (
            User.objects.select_for_update()
            .filter(email=normalized, status=User.Status.ACTIVE, is_active=True)
            .first()
        )
        if user is None:
            salted_hmac(CODE_HASH_SALT, clean_code, algorithm="sha256").hexdigest()
            error_message = "验证码无效或已过期。"
        else:
            now = timezone.now()
            record = (
                LoginCode.objects.select_for_update()
                .filter(user=user, consumed_at__isnull=True, expires_at__gt=now)
                .order_by("-created_at", "-pk")
                .first()
            )
            if record is None or record.attempts >= MAX_ATTEMPTS:
                error_message = "验证码无效或已过期，请重新获取。"
            else:
                expected_hash = _hash_code(user.pk, clean_code)
                if not constant_time_compare(record.code_hash, expected_hash):
                    record.attempts += 1
                    update_fields = ["attempts"]
                    if record.attempts >= MAX_ATTEMPTS:
                        record.consumed_at = now
                        update_fields.append("consumed_at")
                    record.save(update_fields=update_fields)
                    error_message = "验证码不正确，请检查后重试。"
                else:
                    record.consumed_at = now
                    record.save(update_fields=["consumed_at"])
                    record_security_event(
                        user.pk,
                        SecurityEvent.Kind.LOGIN_SUCCEEDED,
                        address=address,
                        metadata={"method": "email_code"},
                    )
                    verified_user = user

    if error_message is not None or verified_user is None:
        raise LoginCodeError(error_message or "验证码无效或已过期。")
    return verified_user
