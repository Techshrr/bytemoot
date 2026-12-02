from unittest.mock import patch

import pytest
from django.utils import timezone
from redis.exceptions import RedisError

from apps.accounts.models import User
from apps.discussions.models import Topic
from apps.nodes.models import Group, Node
from apps.search.services import search_topics


class UnfilteredSearchProvider:
    def search(self, topics, query):
        return Topic.objects.order_by("pk")


@pytest.mark.django_db
def test_search_highlights_literal_title_terms_and_escapes_markup(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="cpp", name="C++")
    member = User.objects.create_superuser("member", "member@example.test", "test-password!")
    Topic.objects.create(
        node=node, author=member, title="C++ <em>线程</em> & TCP", body_md="Notes",
    )
    with patch("apps.web.views._request_budget", return_value=True):
        response = client.get("/search/", {"q": "Ｃ＋＋ 线程"})
    title = "<mark>C++</mark> &lt;em&gt;<mark>线程</mark>&lt;/em&gt; &amp; TCP"
    assert title.encode() in response.content
    assert b"<em>" not in response.content


@pytest.mark.parametrize(("outcome", "status"), [(0, 429), (RedisError(), 503)])
def test_search_unavailable_skips_database_query(client, outcome, status):
    with (
        patch("common.rate_limit.get_redis_client") as get_redis,
        patch("apps.web.views.search_topics") as search_topics,
    ):
        evaluate = get_redis.return_value.eval
        if isinstance(outcome, RedisError):
            evaluate.side_effect = outcome
        else:
            evaluate.return_value = outcome
        response = client.get("/search/", {"q": "IPv6"})
    assert response.status_code == status
    assert response["Retry-After"] == "60"
    assert response["Referrer-Policy"] == "no-referrer"
    assert response["X-Robots-Tag"] == "noindex, nofollow"
    search_topics.assert_not_called()


def test_search_validation_does_not_log_query(client, caplog):
    query = "private-search-" * 10
    response = client.get("/search/", {"q": query})
    assert response.status_code == 400
    assert response["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response["Cache-Control"]
    assert "/search/" in caplog.text
    assert "private-search-" not in caplog.text


@pytest.mark.parametrize("query", ["ﬃ" * 41, "valid\x00invalid"])
def test_search_rejects_invalid_normalized_query_before_rate_limit(client, query):
    with (
        patch("apps.web.views._request_budget") as budget,
        patch("apps.web.views.search_topics") as search,
    ):
        assert client.get("/search/", {"q": query}).status_code == 400
    budget.assert_not_called()
    search.assert_not_called()


@pytest.mark.django_db
def test_signed_in_search_applies_ip_and_account_budgets(client):
    user = User.objects.create_superuser("tester", "tester@example.test", "test-password!")
    client.force_login(user)
    with patch("common.rate_limit.get_redis_client") as get_redis:
        evaluate = get_redis.return_value.eval
        evaluate.return_value = 1
        for address in ("192.0.2.1", "192.0.2.2"):
            assert client.get("/search/", {"q": "IPv6"}, REMOTE_ADDR=address).status_code == 200
    first, second = [call.args[1:] for call in evaluate.call_args_list]
    assert first[0] == second[0] == 2
    assert first[1] != second[1]
    assert first[2] == second[2]
    assert first[3] == second[3] == 30


@pytest.mark.django_db
def test_search_ranks_titles_and_excludes_hidden_content(client, settings):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    author = User.objects.create_superuser("member", "member@example.com", "test-password!")
    exact = Topic.objects.create(node=node, author=author, title="C++", body_md="线程")
    body = Topic.objects.create(node=node, author=author, title="Notes", body_md="C++ 线程")
    Topic.objects.create(
        node=node, author=author, title="Hidden C++", body_md="线程", status=Topic.Status.HIDDEN,
    )
    response = client.get("/search/", {"q": "c++"})
    assert response["Referrer-Policy"] == "no-referrer"
    results = list(response.context["page"])
    assert results == [exact, body]
    assert {"body_md", "author_id", "node_id"} <= results[0].get_deferred_fields()
    assert set(client.get("/search/", {"q": "线程"}).context["page"]) == {exact, body}
    assert not list(client.get("/search/", {"q": "%"}).context["page"])
    assert not list(client.get("/search/", {"q": "线"}).context["page"])
    assert list(client.get("/search/", {"q": "Ｃ＋＋"}).context["page"]) == [exact, body]
    assert set(client.get("/search/", {"q": "Python"}).context["page"]) == {exact, body}
    phrase = Topic.objects.create(node=node, author=author, title="C++ Python", body_md="Notes")
    Topic.objects.create(node=node, author=author, title="Only Python", body_md="Notes")
    assert list(client.get("/search/", {"q": "C++  Python"}).context["page"]) == [
        phrase, body, exact,
    ]
    assert not list(client.get("/search/", {"q": "C++ Rust"}).context["page"])
    phrase.delete()
    exact.is_locked = True
    exact.save(update_fields=["is_locked"])
    assert list(client.get("/search/", {"q": "C++"}).context["page"]) == [body]
    group.status = Group.Status.HIDDEN
    group.save(update_fields=["status"])
    assert not list(client.get("/search/", {"q": "c++"}).context["page"])
    settings.SEARCH_PROVIDER = f"{__name__}.UnfilteredSearchProvider"
    assert not search_topics("C++").exists()
    group.status = Group.Status.ACTIVE
    group.save(update_fields=["status"])
    assert list(search_topics("C++")) == [body, Topic.objects.get(title="Only Python")]


@pytest.mark.django_db
def test_search_pages_are_stable_for_tied_rank_and_activity(client):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="cpp", name="C++")
    author = User.objects.create_superuser("member", "member@example.test", "test-password!")
    timestamp = timezone.now()
    topics = Topic.objects.bulk_create([
        Topic(node=node, author=author, title="C++", body_md="Notes", last_activity_at=timestamp)
        for _ in range(31)
    ])
    with patch("apps.web.views._request_budget", return_value=True):
        first = client.get("/search/", {"q": "C++"})
        second = client.get("/search/?q=C%2B%2B&page=2")
    assert first.status_code == second.status_code == 200
    assert b'href="?q=C%2B%2B&amp;page=2"' in first.content
    assert b'href="?q=C%2B%2B&amp;page=1"' in second.content
    assert list(first.context["page"]) == topics[:0:-1]
    assert list(second.context["page"]) == topics[:1]


@pytest.mark.django_db
def test_search_renders_reply_count_without_n_plus_one_queries(
    client, django_assert_max_num_queries,
):
    group = Group.objects.create(slug="tech", name="Tech")
    node = Node.objects.create(group=group, slug="python", name="Python")
    author = User.objects.create_superuser("member", "member@example.test", "test-password!")
    Topic.objects.bulk_create([
        Topic(node=node, author=author, title=f"Python topic {i}", body_md="Notes", reply_count=i)
        for i in range(25)
    ])
    with (
        patch("apps.web.views._request_budget", return_value=True),
        django_assert_max_num_queries(4),
    ):
        response = client.get("/search/", {"q": "Python"})
    assert response.status_code == 200
    assert b"<mark>Python</mark> topic 24" in response.content


def test_search_rejects_excessive_term_count(client):
    too_many = " ".join(f"w{i}" for i in range(9))
    with patch("apps.web.views._request_budget") as budget:
        response = client.get("/search/", {"q": too_many})
    assert response.status_code == 400
    budget.assert_not_called()
