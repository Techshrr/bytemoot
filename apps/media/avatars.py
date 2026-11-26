from uuid import uuid4

from django.core.exceptions import PermissionDenied
from django.db import OperationalError, transaction
from django.utils import timezone

from apps.accounts.models import Profile, User

from .images import normalize_image
from .models import Asset
from .storage import discard_uncommitted_object, media_storage


def replace_avatar(*, user_id, upload):
    source, width, height = normalize_image(upload, max_side=512)
    storage = media_storage()
    key = f"avatar/{uuid4().hex}"
    stat = storage.put_stream(key, source)
    try:
        with transaction.atomic(durable=True):
            user = User.objects.select_for_update().filter(pk=user_id, is_active=True).first()
            if user is None:
                raise PermissionDenied()
            profile, _ = Profile.objects.get_or_create(
                user=user,
                defaults={"display_name": user.username},
            )
            old = profile.avatar_asset_id
            asset = Asset.objects.create(
                owner=user,
                purpose=Asset.Purpose.AVATAR,
                storage_key=key,
                mime_type="image/png",
                size_bytes=stat.size_bytes,
                sha256=stat.sha256,
                width=width,
                height=height,
                status=Asset.Status.ACTIVE,
            )
            profile.avatar_asset = asset
            profile.save(update_fields=["avatar_asset", "updated_at"])
            if old is not None:
                Asset.objects.filter(pk=old, owner=user, purpose=Asset.Purpose.AVATAR).update(
                    status=Asset.Status.DELETED,
                    deleted_at=timezone.now(),
                )
    except OperationalError:
        # A connection failure during commit can leave the outcome unknown.
        raise
    except Exception:
        discard_uncommitted_object(storage, key)
        raise
    return asset
