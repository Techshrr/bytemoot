"""Audited registration-policy operations."""

import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.accounts.models import User

from .models import ChangeLog, RegistrationPolicy


def _snapshot(policy):
    return {
        name: getattr(policy, name)
        for name in (
            'mode', 'email_signup_enabled', 'google_signup_enabled',
            'github_signup_enabled', 'version',
        )
    }


@transaction.atomic
def update_registration_policy(
    *, actor, mode, reason, email_signup_enabled=None, google_signup_enabled=None,
    github_signup_enabled=None, expected_version=None,
):
    actor = User.objects.select_for_update().filter(
        pk=getattr(actor, 'pk', None), is_active=True, is_superuser=True,
        status=User.Status.ACTIVE,
    ).first()
    if actor is None:
        raise PermissionDenied('An active administrator is required.')
    if mode not in RegistrationPolicy.Mode.values:
        raise ValidationError('Invalid registration mode.')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValidationError('A reason of 1–500 characters is required.')
    channels = {
        "email": email_signup_enabled, "google": google_signup_enabled,
        "github": github_signup_enabled,
    }
    for channel, enabled in channels.items():
        if enabled is not None and type(enabled) is not bool:
            raise ValidationError("Signup flags must be boolean.")
        if enabled and channel != "email" and channel not in settings.SOCIALACCOUNT_PROVIDERS:
            raise ValidationError("Configure the provider before enabling its signup channel.")
    # Never recreate a missing policy as OPEN; deployment must seed it as CLOSED.
    policy = RegistrationPolicy.objects.select_for_update().get(pk=1)
    if expected_version is not None and policy.version != expected_version:
        raise PolicyConflict()
    before = _snapshot(policy)
    policy.mode = mode
    for channel, enabled in channels.items():
        if enabled is not None:
            setattr(policy, f"{channel}_signup_enabled", enabled)
    policy.version += 1
    policy.updated_by = actor
    policy.full_clean()
    policy.save()
    ChangeLog.objects.create(
        actor=actor, subject='registration_policy', old_values=before,
        new_values=_snapshot(policy), reason=reason.strip(), request_id=uuid.uuid4(),
    )
    return policy


class PolicyConflict(Exception):
    pass
