from allauth.account.models import EmailAddress
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog

from .models import SecurityEvent, User
from .security_events import record_security_event


def eligible_users():
    verified = EmailAddress.objects.filter(
        primary=True, verified=True, email__exact=models.OuterRef("email"),
        user_id=models.OuterRef("pk"),
    )
    return User.objects.filter(is_active=True, status=User.Status.ACTIVE).filter(
        models.Exists(verified)
    )


def can_recover_password(user):
    return user is not None and (
        user.has_usable_password() or user.created_via in (User.Origin.GOOGLE, User.Origin.GITHUB)
    )


def queue_password_reset(email):
    try:
        email = User.objects.normalize_email(email)
    except ValidationError:
        return
    with transaction.atomic():
        user = eligible_users().select_for_update().filter(email=email).first()
        if can_recover_password(user):
            window = int(timezone.now().timestamp()) // 300
            OutboxEvent.objects.get_or_create(
                idempotency_key=f"password-reset:{user.pk}:{window}",
                defaults={
                    "event_type": "account.password_reset_requested.v1",
                    "aggregate_type": "user",
                    "aggregate_id": user.pk,
                },
            )


@sensitive_variables()
def reset_password(user_id, token, password, confirmation):
    # Verify token with a lock-free read first to prevent unauthenticated row-lock DoS.
    candidate = eligible_users().filter(pk=user_id).first()
    if not can_recover_password(candidate):
        return False
    if not default_token_generator.check_token(candidate, token):
        return False
    with transaction.atomic():
        user = eligible_users().select_for_update().filter(pk=user_id).first()
        if not can_recover_password(user):
            return False
        if not default_token_generator.check_token(user, token):
            return False
        form = SetPasswordForm(user, {"new_password1": password, "new_password2": confirmation})
        if not form.is_valid():
            return False
        form.save()
        record_security_event(user.pk, SecurityEvent.Kind.PASSWORD_RESET)
        ChangeLog.objects.create(
            actor=user, subject="password_recovered", reason="Verified email recovery",
        )
        return True
