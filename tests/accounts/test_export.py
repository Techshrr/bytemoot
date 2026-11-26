import json
from unittest.mock import patch

import pytest

from apps.accounts.export import latest_export_state, start_account_export
from apps.accounts.models import User
from apps.discussions.models import Reply, Topic
from apps.nodes.models import Group, Node
from apps.siteconfig.models import ChangeLog


@pytest.mark.django_db
def test_account_export_only_includes_current_users_data(client):
    password = "test-only-password!"
    user = User.objects.create_superuser("member", "member@example.com", password)
    other = User.objects.create_superuser("other", "other@example.com", password)
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="general", name="General")
    private_node = Node.objects.create(
        group=group, slug="private", name="Private", status=Node.Status.HIDDEN,
    )
    Topic.objects.create(node=node, author=user, title="Mine", body_md="Mine")
    Topic.objects.create(node=node, author=other, title="Other", body_md="Other")
    Topic.objects.create(
        node=node, author=user, title="Hidden", body_md="Hidden", status=Topic.Status.HIDDEN,
    )
    private_topic = Topic.objects.create(
        node=private_node, author=user, title="Private node topic", body_md="Private",
    )
    Reply.objects.create(topic=private_topic, author=user, floor_no=1, body_md="Private reply")
    url = "/accounts/export/"
    assert client.post(url, {"password": password}).status_code == 302
    client.force_login(user)
    with patch("apps.web.views._auth_budget", return_value=True):
        assert client.post(url, {"password": "wrong"}).status_code == 400
        response = client.post(url, {"password": password})
    assert "no-store" in response["Cache-Control"]
    events = ChangeLog.objects.filter(actor=user, subject="account_data_export").order_by("pk")
    started = events.get()
    assert started.new_values == {"status": "started"}
    rows = [json.loads(line) for line in b"".join(response.streaming_content).splitlines()]
    assert events.count() == 2
    generated = events.last()
    assert generated.request_id == started.request_id
    assert generated.new_values == {"status": "generated"}
    assert generated.created_at >= started.created_at
    assert "已生成" in client.get(url).content.decode()
    client.force_login(other)
    assert "最近一次导出" not in client.get(url).content.decode()
    account, topic = rows
    assert account["data"]["email"] == user.email
    assert "password" not in account["data"]
    assert topic["data"]["title"] == "Mine"


@pytest.mark.django_db
def test_export_state_tracks_latest_request_when_older_stream_finishes_later():
    user = User.objects.create_superuser("member", "member@example.test", "test-password!")
    first = start_account_export(user)
    second = start_account_export(user)
    pending = latest_export_state(user)
    assert pending.new_values == {"status": "started"}

    list(first)
    assert latest_export_state(user).pk == pending.pk
    next(second)
    second.close()
    assert latest_export_state(user).pk == pending.pk
    assert ChangeLog.objects.filter(
        actor=user, subject="account_data_export", new_values__status="generated",
    ).count() == 1
