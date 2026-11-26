import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from apps.accounts.models import User
from apps.interactions.models import NodeFollow
from apps.nodes.models import Group, Node
from apps.siteconfig.models import ChangeLog


@pytest.mark.django_db(transaction=True)
def test_node_alias_migration_preserves_existing_nodes():
    previous = [("nodes", "0001_initial")]
    current = [("nodes", "0002_nodeslugalias")]
    group = Group.objects.create(slug="migration", name="Migration")
    node = Node.objects.create(group=group, slug="existing", name="Existing")
    table = "nodes_node_slug_alias"
    try:
        MigrationExecutor(connection).migrate(previous)
        assert table not in connection.introspection.table_names()
        assert Node.objects.get(pk=node.pk).slug == "existing"
    finally:
        MigrationExecutor(connection).migrate(current)
    assert table in connection.introspection.table_names()
    assert Node.objects.get(pk=node.pk).slug == "existing"


@pytest.mark.django_db
def test_node_rename_preserves_history_and_reserves_old_slugs(client):
    User.objects.create_superuser("operator", "operator@example.test", "test-password!")
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="first", name="Notes")
    options = {
        "actor": "operator", "reason": "Rename node", "group": "tech",
        "name": "Notes", "status": "ACTIVE", "sort_order": 0,
    }
    call_command("configure_node", "node", "first", rename_to="second", **options)
    call_command("configure_node", "node", "second", rename_to="third", **options)
    node.refresh_from_db()
    assert node.slug == "third"
    for slug in ("first", "second"):
        route = reverse("node-detail", args=[slug])
        response = client.get(route)
        assert response.status_code == 301
        assert response.url == reverse("node-detail", args=["third"])
        assert "no-store" in response["Cache-Control"]
        with pytest.raises(CommandError, match="reserved"):
            call_command("configure_node", "node", slug, **options)
    assert ChangeLog.objects.latest("pk").old_values["slug"] == "second"
    group.status = Group.Status.HIDDEN
    group.save(update_fields=["status"])
    assert client.get(reverse("node-detail", args=["first"])).status_code == 404


@pytest.mark.django_db
def test_public_directory_and_detail_enforce_both_visibility_levels(client):
    group = Group.objects.create(slug="tech", name="技术")
    hidden = Group.objects.create(slug="internal", name="隐藏组", status=Group.Status.HIDDEN)
    Node.objects.create(group=group, slug="notes", name="笔记", status=Node.Status.READ_ONLY)
    Node.objects.create(group=group, slug="hidden", name="隐藏节点", status=Node.Status.HIDDEN)
    Node.objects.create(group=hidden, slug="internal-node", name="内部节点")
    response = client.get(reverse("node-directory"))
    assert "笔记" in response.content.decode()
    assert "内部节点" not in response.content.decode()
    assert "隐藏节点" not in response.content.decode()
    assert "只读" in client.get(reverse("node-detail", args=["notes"])).content.decode()
    for slug in ("hidden", "internal-node"):
        assert client.get(reverse("node-detail", args=[slug])).status_code == 404


@pytest.mark.django_db
def test_node_follow_is_private_and_hidden_nodes_can_be_unfollowed(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="notes", name="Python notes")
    owner = User.objects.create_superuser("owner", "owner@example.com", "test-password!")
    other = User.objects.create_superuser("other", "other@example.com", "test-password!")
    action = reverse("follow-node", args=[node.slug])
    listing = reverse("followed-nodes")
    client.force_login(owner)
    for _ in range(2):
        assert client.post(action, {"action": "follow"}).status_code == 302
    assert NodeFollow.objects.count() == 1
    assert b"Python notes" in client.get(listing).content
    client.force_login(other)
    assert b"Python notes" not in client.get(listing).content
    assert client.post(action, {"action": "unfollow"}).status_code == 404
    client.force_login(owner)
    Group.objects.filter(pk=group.pk).update(status=Group.Status.HIDDEN)
    assert b"Python notes" not in client.get(listing).content
    assert client.post(action, {"action": "follow"}).status_code == 404
    assert client.post(action, {"action": "unfollow"}).status_code == 302
    assert not NodeFollow.objects.exists()


@pytest.mark.django_db
def test_configure_node_updates_in_place_and_records_changes(client):
    User.objects.create_superuser("operator", "operator@example.com", "test-password!")
    options = {"actor": "operator", "reason": "Initial setup", "sort_order": 0}
    with pytest.raises(CommandError):
        call_command("configure_node", "group", "tech", name="Tech", status="READ_ONLY", **options)
    call_command("configure_node", "group", "tech", name="Tech", status="ACTIVE", **options)
    call_command(
        "configure_node", "node", "notes", group="tech", name="Notes", status="ACTIVE", **options,
    )
    original_id = Node.objects.get(slug="notes").pk
    call_command(
        "configure_node", "node", "notes", group="tech", name="Notes", status="HIDDEN", **options,
    )
    assert Node.objects.get(slug="notes").pk == original_id
    assert client.get(reverse("node-detail", args=["notes"])).status_code == 404
    change = ChangeLog.objects.filter(subject="nodes_node").latest("pk")
    assert change.old_values["status"] == "ACTIVE"
    assert change.new_values["status"] == "HIDDEN"
