import json
from datetime import timedelta
from io import BytesIO, StringIO
from os import utime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from botocore.exceptions import ClientError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.accounts.models import Profile, User
from apps.discussions.models import Reply, Topic
from apps.media.models import Asset, AttachmentLink
from apps.media.storage import PrivateLocalStorage, media_storage
from apps.nodes.models import Group, Node


@pytest.mark.django_db
def test_media_manifest_includes_private_object_metadata_and_no_credentials(settings):
    settings.MEDIA_STORAGE_BACKEND = "apps.media.r2.PrivateR2Storage"
    settings.R2_BUCKET = "fixture-bucket"
    settings.R2_SECRET_ACCESS_KEY = "fixture-secret"
    owner = User.objects.create_superuser("owner", "owner@example.test", "fixture-password!")
    asset = Asset.objects.create(
        owner=owner, purpose=Asset.Purpose.AVATAR, status=Asset.Status.ACTIVE,
        storage_key="avatar/" + "a" * 32, mime_type="image/png", size_bytes=42, sha256="1" * 64,
    )
    Profile.objects.create(user=owner, avatar_asset=asset, display_name="Owner")
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="general", name="General")
    topic = Topic.objects.create(node=node, author=owner, title="Topic", body_md="Body")
    reply = Reply.objects.create(topic=topic, author=owner, floor_no=1, body_md="Reply")
    for code, references in (("b", {"topic": topic}), ("c", {"reply": reply})):
        attachment = Asset.objects.create(
            owner=owner, purpose=Asset.Purpose.ATTACHMENT, status=Asset.Status.ACTIVE,
            storage_key="attachment/" + code * 32, mime_type="image/png",
            size_bytes=24, sha256="2" * 64,
        )
        AttachmentLink.objects.create(asset=attachment, **references)
    output = StringIO()
    call_command("export_media_manifest", stdout=output)
    header, row, topic_object, reply_object = map(json.loads, output.getvalue().splitlines())
    assert header == {
        "type": "manifest", "version": 1, "backend": settings.MEDIA_STORAGE_BACKEND,
        "storage_root": "fixture-bucket",
    }
    assert row["storage_key"] == asset.storage_key
    assert (row["size_bytes"], row["sha256"]) == (asset.size_bytes, asset.sha256)
    assert row["profile_user_id"] == owner.pk
    assert row["access"] == "private"
    assert (topic_object["topic_id"], topic_object["reply_id"]) == (topic.pk, None)
    assert (reply_object["topic_id"], reply_object["reply_id"]) == (None, reply.pk)
    assert "fixture-secret" not in output.getvalue()


@pytest.mark.django_db
def test_inventory_reports_old_orphan_without_deleting_objects(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    storage = PrivateLocalStorage()
    owner = User.objects.create_superuser("owner", "owner@example.test", "fixture-password!")
    tracked, orphan, recent = ("avatar/" + char * 32 for char in "abc")
    stat = storage.put_stream(tracked, BytesIO(b"tracked"))
    Asset.objects.create(
        owner=owner, purpose=Asset.Purpose.AVATAR, status=Asset.Status.ACTIVE,
        storage_key=tracked, mime_type="image/png", size_bytes=stat.size_bytes, sha256=stat.sha256,
    )
    storage.put_stream(orphan, BytesIO(b"orphan"))
    storage.put_stream(recent, BytesIO(b"pending"))
    old = (timezone.now() - timedelta(days=2)).timestamp()
    for key in (tracked, orphan):
        utime(tmp_path / key, (old, old))
    output = StringIO()
    with pytest.raises(CommandError, match="unreferenced"):
        call_command("check_media_orphans", stdout=output)
    assert output.getvalue().endswith(": 1.\n")
    assert all(storage.exists(key) for key in (tracked, orphan, recent))


def test_private_storage_rejects_unsafe_paths_and_verifies_copy(tmp_path, settings):
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "source"
    source = PrivateLocalStorage()
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "target"
    target = PrivateLocalStorage()
    key = "avatar/" + "a" * 32
    with pytest.raises(ValueError):
        source.put_stream("../outside", BytesIO(b"data"))
    original = source.put_stream(key, BytesIO(b"data"))
    assert source.copy_if_needed(key, target) == original
    assert source.copy_if_needed(key, target) == original
    target.delete(key)
    target.put_stream(key, BytesIO(b"different"))
    with pytest.raises(ValueError):
        source.copy_if_needed(key, target)


def test_private_storage_discards_interrupted_write_and_preserves_existing_key(tmp_path):
    storage = PrivateLocalStorage(tmp_path)
    key = "avatar/" + "a" * 32
    source = SimpleNamespace(read=Mock(side_effect=[b"partial", OSError("Read failed")]))
    with pytest.raises(OSError, match="Read failed"):
        storage.put_stream(key, source)
    assert list((tmp_path / "avatar").iterdir()) == []
    original = storage.put_stream(key, BytesIO(b"complete"))
    with pytest.raises(FileExistsError):
        storage.put_stream(key, BytesIO(b"replacement"))
    assert storage.stat(key) == original
    assert list((tmp_path / "avatar").iterdir()) == [tmp_path / key]


@pytest.mark.parametrize("concurrent_content", [b"original", b"conflict"])
def test_media_copy_verifies_object_created_by_concurrent_writer(tmp_path, concurrent_content):
    source = PrivateLocalStorage(tmp_path / "source")
    target = PrivateLocalStorage(tmp_path / "target")
    key = "attachment/" + "b" * 32
    original = source.put_stream(key, BytesIO(b"original"))
    put_stream = target.put_stream

    def write_after_check(key, stream):
        put_stream(key, BytesIO(concurrent_content))
        return put_stream(key, stream)

    with patch.object(target, "put_stream", side_effect=write_after_check):
        if concurrent_content == b"original":
            assert source.copy_if_needed(key, target) == original
        else:
            with pytest.raises(ValueError, match="Existing media object checksum differs"):
                source.copy_if_needed(key, target)
    with target.get_stream(key) as stored:
        assert stored.read() == concurrent_content


def test_local_media_write_check_validates_readback_and_cleans_up(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    output = StringIO()
    call_command("check_local_media_write", stdout=output)
    assert "passed" in output.getvalue()
    assert list(tmp_path.iterdir()) == []
    with (
        patch("apps.media.storage.link", side_effect=OSError("unsupported")),
        pytest.raises(CommandError, match="hard-link support"),
    ):
        call_command("check_local_media_write")
    assert list(tmp_path.iterdir()) == []


def test_r2_storage_configuration_conditional_write_and_missing_object(settings):
    settings.MEDIA_STORAGE_BACKEND = "apps.media.r2.PrivateR2Storage"
    settings.R2_ENDPOINT_URL = "https://test-account.r2.cloudflarestorage.com"
    settings.R2_BUCKET = "test-bucket"
    settings.R2_ACCESS_KEY_ID = "dummy"
    settings.R2_SECRET_ACCESS_KEY = "dummy"
    key = "avatar/" + "a" * 32
    with patch("apps.media.r2.boto3.client") as factory:
        storage = media_storage()
        client = factory.return_value
        stream = SimpleNamespace(read=Mock(side_effect=[b"im", b"age", b""]))
        meta = storage.put_stream(key, stream)
        assert meta.size_bytes == 5
        assert client.put_object.call_args.kwargs["Body"] == b"image"
        assert client.put_object.call_args.kwargs["IfNoneMatch"] == "*"
        assert client.put_object.call_args.kwargs["Bucket"] == "test-bucket"
        with patch("apps.media.r2.MAX_OBJECT_BYTES", 4), pytest.raises(
            ValueError, match="Invalid media object size",
        ):
            storage.put_stream(key, BytesIO(b"oversized"))
        assert client.put_object.call_count == 1
        client.get_object.return_value = {"Body": BytesIO(b"image")}
        assert storage.stat(key) == meta
        client.head_object.side_effect = ClientError(
            {"ResponseMetadata": {"HTTPStatusCode": 404}}, "HeadObject",
        )
        assert not storage.exists(key)
        client.put_object.side_effect = ClientError(
            {"ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject",
        )
        with pytest.raises(FileExistsError):
            storage.put_stream(key, BytesIO(b"different"))
        now = timezone.now()
        attachment = "attachment/" + "b" * 32
        listings = client.get_paginator.return_value.paginate
        listings.side_effect = [
            iter([{}, {"Contents": [{"Key": key, "LastModified": now}]}]),
            iter([{"Contents": [
                {"Key": "attachment/not-a-media-key", "LastModified": now},
                {"Key": attachment, "LastModified": now},
            ]}]),
        ]
        assert list(storage.iter_objects()) == [(key, now), (attachment, now)]
        assert [call.kwargs["Prefix"] for call in listings.call_args_list] == [
            "avatar/", "attachment/",
        ]
        listings.side_effect = ClientError(
            {"ResponseMetadata": {"HTTPStatusCode": 403}}, "ListObjectsV2",
        )
        with pytest.raises(OSError, match="Cannot list R2"):
            list(storage.iter_objects())


@pytest.mark.django_db
def test_avatar_cleanup_previews_and_preserves_active_referenced_and_recent_files(
    settings, tmp_path,
):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    storage = PrivateLocalStorage()
    owner = User.objects.create_superuser("owner", "owner@example.com", "test-password!")
    now = timezone.now()

    def avatar(code, status, age):
        key = "avatar/" + code * 32
        stat = storage.put_stream(key, BytesIO(b"file"))
        return Asset.objects.create(
            owner=owner, purpose=Asset.Purpose.AVATAR, status=status, storage_key=key,
            mime_type="image/png", size_bytes=stat.size_bytes, sha256=stat.sha256,
            deleted_at=now - timedelta(days=age) if age else None,
        )

    retired = avatar("a", Asset.Status.DELETED, 31)
    linked = avatar("b", Asset.Status.DELETED, 31)
    active = avatar("c", Asset.Status.ACTIVE, 0)
    recent = avatar("d", Asset.Status.DELETED, 1)
    Profile.objects.create(user=owner, display_name="Owner", avatar_asset=linked)
    output = StringIO()
    call_command("purge_retired_avatars", older_than_days=30, stdout=output)
    assert "Eligible avatar files: 1" in output.getvalue()
    assert storage.exists(retired.storage_key)
    call_command("purge_retired_avatars", older_than_days=30, apply=True)
    assert not storage.exists(retired.storage_key)
    assert Asset.objects.filter(pk=retired.pk).exists()
    assert all(storage.exists(asset.storage_key) for asset in (linked, active, recent))


@pytest.mark.django_db
def test_verify_active_media_detects_changed_and_missing_files(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    storage = PrivateLocalStorage()
    owner = User.objects.create_superuser("owner", "owner@example.com", "test-password!")
    key = "avatar/" + "a" * 32
    stat = storage.put_stream(key, BytesIO(b"good"))
    Asset.objects.create(
        owner=owner, purpose=Asset.Purpose.AVATAR, status=Asset.Status.ACTIVE,
        storage_key=key, mime_type="image/png", size_bytes=stat.size_bytes, sha256=stat.sha256,
    )
    out = StringIO()
    call_command("verify_media_objects", stdout=out)
    assert "Checked 1; missing 0; mismatched 0" in out.getvalue()
    for replacement, expected in ((b"evil", "missing 0; mismatched 1"),
                                  (None, "missing 1; mismatched 0")):
        storage.delete(key)
        if replacement is not None:
            storage.put_stream(key, BytesIO(replacement))
        out = StringIO()
        with pytest.raises(CommandError):
            call_command("verify_media_objects", stdout=out, stderr=StringIO())
        assert expected in out.getvalue()


@pytest.mark.django_db
def test_media_copy_preserves_source_and_refuses_conflicting_destination(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "destination"
    target = PrivateLocalStorage()
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "source"
    source = PrivateLocalStorage()
    user = User.objects.create_superuser("owner", "owner@example.com", "test-password!")
    key = "attachment/" + "b" * 32
    stat = source.put_stream(key, BytesIO(b"image"))
    Asset.objects.create(
        owner=user, purpose=Asset.Purpose.ATTACHMENT, status=Asset.Status.ACTIVE,
        storage_key=key, mime_type="image/png", size_bytes=stat.size_bytes, sha256=stat.sha256,
    )

    class TestDestination:
        def __new__(cls):
            return target

    command = "apps.media.management.commands.copy_media_objects"
    with patch(f"{command}.PrivateR2Storage", TestDestination):
        call_command("copy_media_objects", stdout=StringIO())
        assert not target.exists(key)
        call_command("copy_media_objects", apply=True, stdout=StringIO())
        call_command("copy_media_objects", apply=True, stdout=StringIO())
        assert target.stat(key) == source.stat(key) == stat
        target.delete(key)
        conflict = target.put_stream(key, BytesIO(b"other"))
        with pytest.raises(CommandError):
            call_command("copy_media_objects", apply=True, stdout=StringIO(), stderr=StringIO())
        assert target.stat(key) == conflict
        assert source.stat(key) == stat

    backup = tmp_path / "backup"
    call_command("copy_media_objects", backup_directory=backup, stdout=StringIO())
    assert not backup.exists()
    call_command("copy_media_objects", backup_directory=backup, apply=True, stdout=StringIO())
    assert PrivateLocalStorage(backup).stat(key) == source.stat(key)
    with pytest.raises(CommandError, match="separate"):
        call_command("copy_media_objects", backup_directory=tmp_path / "source" / "inside",
                     apply=True, stdout=StringIO())


@pytest.mark.django_db
def test_copy_media_from_r2_to_local_preserves_key_and_checksum(settings, tmp_path):
    class SimulatedR2(PrivateLocalStorage):
        pass

    settings.PRIVATE_MEDIA_ROOT = tmp_path / "r2"
    source = SimulatedR2()
    key = "avatar/" + "c" * 32
    stat = source.put_stream(key, BytesIO(b"existing image"))
    owner = User.objects.create_superuser("owner", "owner@example.test", "fixture-password!")
    Asset.objects.create(
        owner=owner, purpose=Asset.Purpose.AVATAR, status=Asset.Status.ACTIVE, storage_key=key,
        mime_type="image/png", size_bytes=stat.size_bytes, sha256=stat.sha256,
    )
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "local"
    local = PrivateLocalStorage()
    command = "apps.media.management.commands.copy_media_objects"
    with (
        patch(f"{command}.PrivateR2Storage", SimulatedR2),
        patch(f"{command}.media_storage", return_value=source),
    ):
        call_command("copy_media_objects", to_local=True, stdout=StringIO())
        assert not local.exists(key)
        for _ in range(2):
            call_command("copy_media_objects", to_local=True, apply=True, stdout=StringIO())
    assert local.stat(key) == source.stat(key) == stat


@pytest.mark.django_db
def test_media_backup_resumes_after_partial_destination_failure(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "source"
    source = PrivateLocalStorage()
    backup_path = tmp_path / "backup"
    backup = PrivateLocalStorage(backup_path)
    owner = User.objects.create_superuser("owner", "owner@example.test", "fixture-password!")
    first, second = ("attachment/" + char * 32 for char in "ab")
    expected = {}
    for key in (first, second):
        stat = source.put_stream(key, BytesIO(key.encode()))
        expected[key] = stat
        Asset.objects.create(
            owner=owner, purpose=Asset.Purpose.ATTACHMENT, status=Asset.Status.ACTIVE,
            storage_key=key, mime_type="image/png", size_bytes=stat.size_bytes, sha256=stat.sha256,
        )

    put_stream = PrivateLocalStorage.put_stream

    def fail_second_write(storage, key, stream):
        if key == second:
            raise OSError("Temporary destination failure")
        return put_stream(storage, key, stream)

    options = {"backup_directory": backup_path, "apply": True, "stderr": StringIO()}
    output = StringIO()
    with (
        patch.object(PrivateLocalStorage, "put_stream", fail_second_write),
        pytest.raises(CommandError, match="before switching storage"),
    ):
        call_command("copy_media_objects", stdout=output, **options)
    assert "Copied or verified: 1. Failed: 1." in output.getvalue()
    assert backup.stat(first) == expected[first]
    assert not backup.exists(second)

    with patch.object(
        PrivateLocalStorage, "put_stream", autospec=True, side_effect=put_stream,
    ) as put:
        call_command("copy_media_objects", stdout=StringIO(), **options)
    assert [call.args[1] for call in put.call_args_list] == [second]
    assert {key: backup.stat(key) for key in expected} == expected
    assert {key: source.stat(key) for key in expected} == expected
    assert Asset.objects.filter(status=Asset.Status.ACTIVE).count() == 2
