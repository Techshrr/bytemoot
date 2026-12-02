from io import BytesIO
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.accounts.models import Profile, User
from apps.discussions.models import Reply, Topic
from apps.nodes.models import Group, Node


@pytest.mark.django_db
def test_member_profile_access_and_public_fields(client):
    user = User.objects.create_superuser("member", "private@example.com", "test-password!")
    edit = "/accounts/profile/"
    public = f"/u/{user.pk}"
    assert client.get(edit).status_code == 302
    assert client.get(public).status_code == 200
    legacy = client.get("/members/member/")
    assert legacy.status_code == 301 and legacy.url == public
    client.force_login(user)
    data = {
        "display_name": "昵称", "bio": "<strong>简介</strong>",
        "website_url": "https://example.com", "timezone": "UTC",
    }
    assert client.post(edit, {**data, "website_url": "javascript:alert(1)"}).status_code == 400
    assert not Profile.objects.exists()
    assert client.post(edit, data).url == public
    client.logout()
    page = client.get(public).content.decode()
    assert "昵称" in page and "&lt;strong&gt;" in page
    assert "private@example.com" not in page
    User.objects.filter(pk=user.pk).update(status=User.Status.SUSPENDED, is_active=False)
    assert client.get(public).status_code == 404
    assert client.get("/members/member/").status_code == 404


@pytest.mark.django_db
def test_avatar_upload_reencodes_and_invalidates_replaced_image(client, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = tmp_path
    user = User.objects.create_superuser("member", "member@example.com", "test-password!")
    client.force_login(user)
    url = "/accounts/profile/avatar/"
    data = BytesIO()
    Image.new("RGB", (800, 400)).save(data, format="JPEG")
    with patch("apps.web.views._auth_budget", return_value=True):
        invalid = SimpleUploadedFile("fake.png", b"<svg/>", content_type="image/png")
        assert client.post(url, {"avatar": invalid}).status_code == 400
        assert not Profile.objects.exists()
        ids = []
        for _ in range(2):
            upload = SimpleUploadedFile("image.bin", data.getvalue())
            assert client.post(url, {"avatar": upload}).status_code == 302
            ids.append(Profile.objects.get(user=user).avatar_asset_id)
    client.logout()
    assert client.get(f"/media/avatars/{ids[0]}/").status_code == 404
    response = client.get(f"/media/avatars/{ids[1]}/")
    assert response["Content-Type"] == "image/png"
    with Image.open(BytesIO(b"".join(response.streaming_content))) as image:
        assert image.size == (512, 256)


@pytest.mark.django_db
def test_member_profile_lists_only_public_topics_and_replies(client):
    user = User.objects.create_superuser("author", "author@example.com", "test-password!")
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    hidden_node = Node.objects.create(
        group=group, slug="secret", name="Secret", status=Node.Status.HIDDEN,
    )
    pub_topic = Topic.objects.create(node=node, author=user, title="Visible topic", body_md="Body")
    hidden_topic = Topic.objects.create(
        node=node, author=user, title="Hidden topic", body_md="Body", status=Topic.Status.HIDDEN,
    )
    hidden_node_topic = Topic.objects.create(
        node=hidden_node, author=user, title="Secret node topic", body_md="Body",
    )
    Reply.objects.create(topic=pub_topic, author=user, floor_no=1, body_md="Public reply")
    Reply.objects.create(
        topic=pub_topic, author=user, floor_no=2, body_md="Hidden reply",
        status=Topic.Status.HIDDEN,
    )
    Reply.objects.create(topic=hidden_topic, author=user, floor_no=1, body_md="Reply on hidden")
    Reply.objects.create(
        topic=hidden_node_topic, author=user, floor_no=1, body_md="Reply in hidden node",
    )
    page = client.get(f"/u/{user.pk}").content.decode()
    assert "Visible topic" in page
    assert "#1 楼" in page
    assert "#2 楼" not in page
    assert "Hidden topic" not in page
    assert "Secret node topic" not in page

