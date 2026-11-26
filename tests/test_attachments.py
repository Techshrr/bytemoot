from io import BytesIO
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, OperationalError
from PIL import Image

from apps.accounts.models import User
from apps.discussions.models import Reply, Topic
from apps.media.attachments import attach_image
from apps.media.models import Asset, AttachmentLink
from apps.media.storage import PrivateLocalStorage
from apps.nodes.models import Group, Node


@pytest.mark.django_db
@pytest.mark.parametrize(("target", "failure", "objects_left"), [
    ("PrivateLocalStorage.put_stream", OSError, 0),
    ("AttachmentLink.objects.create", IntegrityError, 0),
    ("AttachmentLink.objects.create", OperationalError, 1),
])
def test_attachment_write_failures(settings, tmp_path, target, failure, objects_left):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    owner = User.objects.create_superuser("owner", "owner@example.test", "fixture-password!")
    topic = Topic.objects.create(node=node, author=owner, title="Topic", body_md="Body")
    image = BytesIO()
    Image.new("RGB", (10, 10)).save(image, format="PNG")
    upload = SimpleUploadedFile("fixture.png", image.getvalue())
    module = "storage" if target.startswith("PrivateLocalStorage") else "attachments"
    with patch(f"apps.media.{module}.{target}", side_effect=failure), pytest.raises(failure):
        attach_image(user_id=owner.pk, node_id=node.pk, topic_id=topic.pk, reply_id=None,
                     upload=upload)
    assert not Asset.objects.exists()
    assert not AttachmentLink.objects.exists()
    assert len(list(PrivateLocalStorage().iter_objects())) == objects_left


@pytest.mark.django_db
def test_reply_image_requires_owner_and_stops_serving_when_hidden(client, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "source"
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    owner = User.objects.create_superuser("owner", "owner@example.com", "test-password!")
    other = User.objects.create_superuser("other", "other@example.com", "test-password!")
    topic = Topic.objects.create(node=node, author=other, title="Topic", body_md="Body")
    reply = Reply.objects.create(topic=topic, author=owner, floor_no=1, body_md="Reply")
    post_url = f"/topics/{topic.pk}/replies/{reply.pk}/attachments/"
    image = BytesIO()
    Image.new("RGB", (10, 10)).save(image, format="PNG")
    client.force_login(other)
    assert client.post(post_url).status_code == 403
    client.force_login(owner)
    with patch("apps.web.views._auth_budget", return_value=True):
        upload = SimpleUploadedFile("valid.png", image.getvalue())
        assert client.post(post_url, {"image": upload}).status_code == 302
    link = AttachmentLink.objects.get(reply=reply)
    image_url = f"/media/attachments/{link.asset_id}/"
    client.logout()
    response = client.get(image_url)
    assert response["Content-Type"] == "image/png"
    original = b"".join(response.streaming_content)
    assert original.startswith(b"\x89PNG")
    assert image_url.encode() in client.get(f"/topics/{topic.pk}/").content
    source = PrivateLocalStorage()
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "destination"
    destination = PrivateLocalStorage()
    key = link.asset.storage_key
    assert source.copy_if_needed(key, destination) == source.stat(key)
    response = client.get(image_url)
    assert b"".join(response.streaming_content) == original
    Reply.objects.filter(pk=reply.pk).update(status=Topic.Status.HIDDEN)
    assert client.get(image_url).status_code == 404
    assert destination.exists(key)
