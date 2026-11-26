from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from .models import Profile, User


def validate_timezone(value):
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValidationError("请输入有效的时区，例如 UTC 或 Asia/Shanghai。") from None


@transaction.atomic
def save_profile(*, user_id, display_name, bio, website_url, timezone):
    user = (
        User.objects.select_for_update()
        .filter(
            pk=user_id,
            status=User.Status.ACTIVE,
            is_active=True,
        )
        .first()
    )
    if user is None:
        raise PermissionDenied()
    validate_timezone(timezone)
    profile = Profile.objects.filter(user=user).first() or Profile(user=user)
    profile.display_name = display_name.strip() or user.username
    profile.bio = bio
    profile.website_url = website_url or None
    profile.timezone = timezone
    profile.full_clean(validate_unique=False)
    profile.save()
    return profile
