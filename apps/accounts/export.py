import json
from uuid import uuid4

from django.core.serializers.json import DjangoJSONEncoder

from apps.discussions.models import Reply, Topic
from apps.discussions.selectors import public_topics
from apps.interactions.models import Bookmark, NodeFollow, TopicFollow
from apps.siteconfig.models import ChangeLog

from .models import Profile

EXPORT_SUBJECT = "account_data_export"


def start_account_export(user):
    request_id = uuid4()
    ChangeLog.objects.create(
        actor=user, subject=EXPORT_SUBJECT, request_id=request_id,
        new_values={"status": "started"}, reason="Self-service account export",
    )

    def stream():
        yield from export_account(user)
        ChangeLog.objects.create(
            actor=user, subject=EXPORT_SUBJECT, request_id=request_id,
            new_values={"status": "generated"}, reason="Self-service account export",
        )

    return stream()


def latest_export_state(user):
    events = ChangeLog.objects.filter(actor=user, subject=EXPORT_SUBJECT).order_by("-pk")
    latest_request = events.filter(new_values__status="started").values("request_id")[:1]
    return events.filter(request_id__in=latest_request).first()


def export_account(user):
    """Yield personal data as newline-delimited JSON."""

    def line(kind, data):
        return (
            json.dumps({"type": kind, "data": data}, cls=DjangoJSONEncoder, ensure_ascii=False)
            + "\n"
        )

    yield line(
        "account",
        {
            "username": user.username,
            "email": user.email,
            "status": user.status,
            "created_at": user.date_joined,
        },
    )
    sources = (
        (
            "profile",
            Profile.objects.filter(user=user),
            ("display_name", "bio", "website_url", "timezone", "updated_at"),
        ),
        (
            "topic",
            public_topics().filter(author=user),
            ("id", "node_id", "title", "body_md", "created_at"),
        ),
        (
            "reply",
            Reply.objects.filter(
                author=user, status=Topic.Status.PUBLISHED,
                topic__in=public_topics().order_by(),
            ),
            ("id", "topic_id", "floor_no", "body_md", "created_at"),
        ),
        ("bookmark", Bookmark.objects.filter(user=user), ("topic_id", "created_at")),
        ("topic_follow", TopicFollow.objects.filter(user=user), ("topic_id", "created_at")),
        ("node_follow", NodeFollow.objects.filter(user=user), ("node_id", "created_at")),
    )
    for kind, queryset, fields in sources:
        for row in queryset.order_by("pk").values(*fields).iterator(chunk_size=500):
            yield line(kind, row)
