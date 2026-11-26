import json

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import F, OuterRef, Subquery

from apps.accounts.models import Profile
from apps.media.models import Asset


class Command(BaseCommand):
    help = "Write private media metadata as a versioned NDJSON manifest."

    def handle(self, *args, **options):
        backend = settings.MEDIA_STORAGE_BACKEND
        root = {
            "apps.media.storage.PrivateLocalStorage": str(settings.PRIVATE_MEDIA_ROOT),
            "apps.media.r2.PrivateR2Storage": settings.R2_BUCKET,
        }.get(backend)
        self.stdout.write(json.dumps({
            "type": "manifest", "version": 1, "backend": backend, "storage_root": root,
        }))
        profile = Profile.objects.filter(
            user_id=OuterRef("owner_id"), avatar_asset_id=OuterRef("pk"),
        ).values("user_id")[:1]
        assets = Asset.objects.order_by("pk").values(
            "id", "storage_key", "size_bytes", "sha256", "mime_type", "status", "purpose",
            profile_user_id=Subquery(profile),
            topic_id=F("attachmentlink__topic_id"),
            reply_id=F("attachmentlink__reply_id"),
        )
        for asset in assets.iterator(chunk_size=500):
            self.stdout.write(json.dumps({"type": "object", "access": "private", **asset}))
