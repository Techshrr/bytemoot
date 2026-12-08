from typing import Protocol

from django.db.models import Case, Q, QuerySet, Value, When

from apps.discussions.models import Topic
from apps.nodes.selectors import public_nodes


class SearchProvider(Protocol):
    def search(self, topics: QuerySet[Topic], query: str) -> QuerySet[Topic]: ...


class PostgreSQLSearchProvider:
    """Search canonical PostgreSQL rows without a secondary index to synchronize."""

    def term_filter(self, term):
        return (
            Q(title__icontains=term)
            | Q(node__name__icontains=term)
            | (Q(read_permission=Topic.ReadPermission.PUBLIC) & Q(body_md__icontains=term))
        )

    def search(self, topics, query):
        words = query.split()
        terms = list(dict.fromkeys(words))[:8]
        phrase = " ".join(words)
        for term in terms:
            topics = topics.filter(self.term_filter(term))
        return (
            topics.annotate(
                relevance=Case(
                    When(title__iexact=phrase, then=Value(4)),
                    When(title__icontains=phrase, then=Value(3)),
                    When(node__name__icontains=phrase, then=Value(2)),
                    When(
                        read_permission=Topic.ReadPermission.PUBLIC,
                        body_md__icontains=phrase,
                        then=Value(1),
                    ),
                    default=Value(0),
                )
            )
            .order_by("-relevance", "-last_activity_at", "-pk")
        )


class PostgreSQLTrigramSearchProvider(PostgreSQLSearchProvider):
    """Allow PostgreSQL to use trigram indexes for the title and body candidates."""

    def search(self, topics, query):
        # A short word within %...% cannot narrow a trigram index scan.
        if any(len(term) < 3 for term in query.split()):
            return PostgreSQLSearchProvider().search(topics, query)
        return super().search(topics, query)

    def term_filter(self, term):
        text_matches = Topic.objects.filter(
            Q(title__icontains=term)
            | (Q(read_permission=Topic.ReadPermission.PUBLIC) & Q(body_md__icontains=term))
        ).values("pk")
        node_matches = public_nodes().filter(name__icontains=term).values("pk")
        return Q(pk__in=text_matches) | Q(node_id__in=node_matches)
