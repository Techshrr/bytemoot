from unicodedata import name, normalize

from django.conf import settings
from django.utils.module_loading import import_string

from apps.discussions.selectors import public_topic_filter, public_topics

MAX_QUERY_LENGTH = 120
MAX_QUERY_TERMS = 8


def normalize_query(query):
    return normalize("NFKC", query).strip()


def query_terms(query):
    return list(dict.fromkeys(query.split()))


def search_topics(query):
    public = public_topics().filter(is_locked=False)
    query = normalize_query(query)
    if not query or len(query) > MAX_QUERY_LENGTH or "\x00" in query:
        return public.none()
    if len(query_terms(query)) > MAX_QUERY_TERMS:
        return public.none()
    if len(query) == 1 and name(query, "").startswith("CJK UNIFIED IDEOGRAPH-"):
        return public.none()
    provider = import_string(settings.SEARCH_PROVIDER)()
    return (
        provider.search(public, query)
        .filter(public_topic_filter(), is_locked=False)
        .select_related(None)
        .only(
            "pk",
            "title",
            "kind",
            "resolution_status",
            "read_permission",
            "min_read_level",
            "is_pinned",
            "is_locked",
            "reply_count",
        )
    )
