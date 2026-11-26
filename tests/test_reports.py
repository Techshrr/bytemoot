from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.accounts.models import User
from apps.discussions.models import Reply, Topic
from apps.moderation.models import Action, Report
from apps.moderation.services import set_node_moderator
from apps.nodes.models import Group, Node


@pytest.mark.django_db(transaction=True)
def test_publish_reply_and_moderation_change_visibility_across_community(client, monkeypatch):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="linux", name="Linux")
    author, reader = [
        User.objects.create(
            username=name, email=f"{name}@example.test", created_via=User.Origin.EMAIL,
            status=User.Status.ACTIVE, is_active=True,
        )
        for name in ("author", "reader")
    ]
    admin = User.objects.create_superuser("admin", "admin@example.test", "test-password!")
    set_node_moderator(actor_id=admin.pk, user_id=reader.pk, node_id=node.pk, enabled=True)
    monkeypatch.setattr("apps.web.views._auth_budget", lambda *args: True)
    monkeypatch.setattr("apps.web.views._request_budget", lambda *args, **kwargs: True)
    title = "Kernel release discussion"
    client.force_login(author)
    posted = client.post(reverse("new-topic", args=[node.slug]), {
        "title": title, "body_md": "Discuss the upcoming release.",
    })
    topic = Topic.objects.get(title=title)
    detail = reverse("topic-detail", args=[topic.pk])
    assert posted.status_code == 302 and posted.url == detail
    assert client.post(
        reverse("follow-topic", args=[topic.pk]), {"action": "follow"},
    ).status_code == 302

    client.force_login(reader)
    assert client.post(detail, {"body_md": "Release feedback"}).status_code == 302
    assert client.post(reverse("report-topic", args=[topic.pk]), {
        "category": "SPAM", "reason": "Reported from the topic page",
    }).status_code == 201
    report = Report.objects.get(topic=topic)
    call_command("run_notification_worker", once=True)

    public_pages = [reverse("home"), reverse("node-detail", args=[node.slug])]
    search_url = reverse("search")
    client.force_login(author)
    assert client.post(
        reverse("bookmark-topic", args=[topic.pk]), {"action": "save"},
    ).status_code == 302
    member_pages = [reverse("bookmarks"), reverse("notifications")]
    for url in public_pages + member_pages:
        assert title.encode() in client.get(url).content
    assert list(client.get(search_url, {"q": title}).context["page"]) == [topic]
    assert b"Release feedback" in client.get(detail).content

    client.force_login(reader)
    assert client.post(reverse("review-report", args=[report.pk]), {
        "decision": "hide", "reason": "Confirmed report",
    }).status_code == 302
    assert Action.objects.get(report=report).actor_id == reader.pk
    client.logout()
    hidden = client.get(detail)
    assert hidden.status_code == 404
    assert b"Discuss the upcoming release." not in hidden.content
    assert b"Release feedback" not in hidden.content
    for url in public_pages:
        assert title.encode() not in client.get(url).content
    assert not list(client.get(search_url, {"q": title}).context["page"])
    client.force_login(author)
    for url in member_pages:
        assert title.encode() not in client.get(url).content


@pytest.mark.django_db
def test_report_checks_reply_membership_and_visibility(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    reporter = User.objects.create_superuser("member", "member@example.com", "test-password!")
    topic = Topic.objects.create(node=node, author=reporter, title="Topic", body_md="Body")
    other = Topic.objects.create(node=node, author=reporter, title="Other", body_md="Body")
    reply = Reply.objects.create(topic=topic, author=reporter, floor_no=1, body_md="Reply")
    route = reverse("report-reply", args=[topic.pk, reply.pk])
    data = {"category": "SPAM", "reason": "Repeated advertisement"}
    assert client.post(route, data).status_code == 302
    client.force_login(reporter)
    assert client.post(reverse("report-reply", args=[other.pk, reply.pk]), data).status_code == 404
    with patch("apps.web.views._auth_budget", return_value=True):
        assert client.post(route, data).status_code == 201
    report = Report.objects.get()
    assert report.reply_id == reply.pk and report.reporter_id == reporter.pk
    assert report.topic_id is None and report.status == Report.Status.OPEN
    Topic.objects.filter(pk=topic.pk).update(status=Topic.Status.HIDDEN)
    assert client.post(route, data).status_code == 404


@pytest.mark.django_db
def test_review_hides_reply_updates_count_and_records_only_one_action(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    admin = User.objects.create_superuser("admin", "admin@example.com", "test-password!")
    member = User.objects.create(
        username="member",
        email="member@example.com",
        created_via=User.Origin.EMAIL,
        status=User.Status.ACTIVE,
        is_active=True,
    )
    topic = Topic.objects.create(
        node=node,
        author=member,
        title="Topic",
        body_md="Body",
        reply_count=1,
        next_floor_no=2,
    )
    reply = Reply.objects.create(topic=topic, author=member, floor_no=1, body_md="Hidden text")
    report = Report.objects.create(reporter=member, reply=reply, reason="Spam")
    url = reverse("review-report", args=[report.pk])
    decision = {"decision": "hide", "reason": "Repeated advertisement"}
    client.force_login(member)
    assert client.get(reverse("report-queue")).status_code == 403
    assert client.post(url, decision).status_code == 403
    client.force_login(admin)
    assert client.post(url, decision).status_code == 302
    assert client.post(url, decision).status_code == 409
    report.refresh_from_db()
    topic.refresh_from_db()
    assert report.status == Report.Status.RESOLVED
    assert (topic.reply_count, topic.next_floor_no) == (0, 2)
    assert b"Hidden text" not in client.get(reverse("topic-detail", args=[topic.pk])).content
    action = Action.objects.get(report=report)
    assert (action.actor_id, action.action, action.reply_id) == (admin.pk, "HIDE_REPLY", reply.pk)
    archive = client.get(reverse("report-queue"), {"status": "closed"})
    assert list(archive.context["page"]) == [report]
    restoration = {"decision": "restore", "reason": "Appeal upheld"}
    assert client.post(url, restoration).status_code == 302
    assert client.post(url, restoration).status_code == 409
    topic.refresh_from_db()
    assert (topic.reply_count, topic.next_floor_no) == (1, 2)
    assert b"Hidden text" in client.get(reverse("topic-detail", args=[topic.pk])).content
    assert Action.objects.filter(report=report, action="RESTORE").count() == 1


@pytest.mark.django_db
def test_node_moderator_queue_and_direct_access_follow_grant(client):
    group = Group.objects.create(slug="tech", name="Tech")
    admin = User.objects.create_superuser("admin", "admin@example.com", "test-password!")
    moderator = User.objects.create(
        username="moderator",
        email="moderator@example.com",
        created_via=User.Origin.EMAIL,
        status=User.Status.ACTIVE,
        is_active=True,
    )
    nodes = [Node.objects.create(group=group, slug=slug, name=slug) for slug in ("one", "two")]
    topics = [
        Topic.objects.create(node=node, author=admin, title=node.name, body_md="Body")
        for node in nodes
    ]
    reports = [
        Report.objects.create(topic=topic, reporter=admin, reason="Spam") for topic in topics
    ]
    grant = {"actor_id": admin.pk, "user_id": moderator.pk, "node_id": nodes[0].pk}
    set_node_moderator(**grant, enabled=True)
    client.force_login(moderator)
    page = client.get(reverse("report-queue")).context["page"]
    assert list(page) == reports[:1]
    control = {"action": "LOCK_TOPIC", "reason": "Discussion cooling off"}
    foreign_control = reverse("moderate-topic", args=[topics[1].pk])
    own_control = reverse("moderate-topic", args=[topics[0].pk])
    assert client.post(foreign_control, control).status_code == 403
    assert client.post(own_control, control).status_code == 302
    assert client.post(own_control, control).status_code == 302
    assert Action.objects.filter(topic=topics[0], action="LOCK_TOPIC").count() == 1
    assert client.post(reverse("topic-detail", args=[topics[0].pk]), {
        "body_md": "Reply to locked thread",
    }).status_code == 403
    assert client.post(own_control, {**control, "action": "PIN_TOPIC"}).status_code == 302
    topics[0].refresh_from_db()
    assert topics[0].is_pinned and topics[0].is_locked
    decision = {"decision": "hide", "reason": "Confirmed spam"}
    assert client.post(reverse("review-report", args=[reports[1].pk]), decision).status_code == 404
    assert client.post(reverse("review-report", args=[reports[0].pk]), decision).status_code == 302
    set_node_moderator(**grant, enabled=False)
    assert client.get(reverse("report-queue")).status_code == 403
