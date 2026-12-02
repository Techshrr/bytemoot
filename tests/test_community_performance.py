import json
import os
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.models import User
from apps.discussions.models import Reply, Topic
from apps.nodes.models import Group, Node
from apps.web.templatetags.discussion_text import _render_short

REPLY_COUNT = 100
CLIENTS = 4
REQUESTS_PER_CLIENT = 20
COLD_REQUESTS = 10


def sample(url):
    opener = build_opener(ProxyHandler({}))
    samples = []
    for _ in range(REQUESTS_PER_CLIENT):
        start = perf_counter()
        try:
            with opener.open(url, timeout=10) as response:
                response.read()
                status = response.status
        except HTTPError as error:
            status = error.code
            error.close()
        except OSError:
            status = None
        samples.append(((perf_counter() - start) * 1000, status))
    return samples


@pytest.mark.skipif(os.environ.get("BYTEMOOT_COMMUNITY_BENCH") != "1", reason="opt-in benchmark")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("topic_count", [1_000, 10_000, 100_000], ids=["small", "target", "stress"])
def test_community_performance_baseline(topic_count, live_server):
    group = Group.objects.create(slug="bench", name="Benchmark")
    node = Node.objects.create(group=group, slug="bench", name="Benchmark")
    author = User.objects.create_superuser("bench", "bench@example.test", "test-password!")
    Topic.objects.bulk_create(
        [
            Topic(node=node, author=author, title=f"Topic {index}", body_md="Synthetic body " * 40)
            for index in range(topic_count - 1)
        ],
        batch_size=500,
    )
    topic = Topic.objects.create(
        node=node, author=author, title="Active benchmark topic", body_md="Synthetic topic.",
        reply_count=REPLY_COUNT, next_floor_no=REPLY_COUNT + 1,
    )
    Reply.objects.bulk_create([
        Reply(
            topic=topic, author=author, floor_no=floor,
            body_md=f"Reply {floor}. " + "Synthetic **reply** " * 20,
        )
        for floor in range(1, REPLY_COUNT + 1)
    ])
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE discussions_topic, discussions_reply, nodes_node, nodes_group")
    for route, path in (
        ("home", reverse("home")),
        ("topic", reverse("topic-detail", args=[topic.pk])),
    ):
        url = live_server.url.replace("://localhost:", "://127.0.0.1:") + path
        with build_opener(ProxyHandler({})).open(url, timeout=5) as probe:
            assert probe.status == 200
            probe.read()
        with CaptureQueriesContext(connection) as queries:
            response = Client().get(path)
        assert response.status_code == 200
        captured_queries = queries.captured_queries
        query_count = len(captured_queries)
        assert query_count > 0
        cold_timings = []
        if route == "topic":
            browser = Client()
            for _ in range(COLD_REQUESTS):
                _render_short.cache_clear()
                start = perf_counter()
                response = browser.get(path)
                cold_timings.append((perf_counter() - start) * 1000)
                assert response.status_code == 200
            cold_timings.sort()
        with ThreadPoolExecutor(max_workers=CLIENTS) as executor:
            started = perf_counter()
            batches = list(executor.map(sample, [url] * CLIENTS))
            elapsed = perf_counter() - started
        timings = sorted(duration for batch in batches for duration, _ in batch)
        errors = sum(status != 200 for batch in batches for _, status in batch)
        # Trace separately so allocation instrumentation does not affect timings.
        browser = Client()
        tracemalloc.start()
        try:
            memory_response = browser.get(path)
            _, python_peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        print(json.dumps({
            "route": route, "clients": CLIENTS, "requests": len(timings),
            "transport": "loopback HTTP",
            "topics": topic_count, "replies": REPLY_COUNT, "sql_queries": query_count,
            "requests_per_second": round(len(timings) / elapsed, 2),
            "errors": errors,
            "error_rate": errors / len(timings),
            "single_request_traced_python_peak_bytes": python_peak_bytes,
            **{f"p{p}_ms": round(timings[ceil(p * len(timings) / 100) - 1], 2)
               for p in (50, 95, 99)},
        }))
        assert errors == 0
        assert memory_response.status_code == 200
        # F-22: Explicit SQL query count & p95 regression ceilings (configurable for slower CI).
        max_sql = 6 if route == "home" else 8
        assert query_count <= max_sql, f"{route} executed {query_count} SQL queries (> {max_sql})"
        p95_ms = timings[ceil(95 * len(timings) / 100) - 1]
        max_p95_ms = float(os.environ.get("BYTEMOOT_BENCH_MAX_P95_MS", "2000"))
        assert p95_ms <= max_p95_ms, f"{route} p95={p95_ms:.2f}ms exceeded {max_p95_ms}ms"
        if os.environ.get("BYTEMOOT_COMMUNITY_SQL_PLAN") == "1":
            explain_read_queries(route, topic_count, captured_queries)
        if route == "home" and os.environ.get("BYTEMOOT_COMMUNITY_COMPARE_FEED_INDEX") == "1":
            compare_feed_index(path, topic_count, response)
        if cold_timings:
            print(json.dumps({
                "route": route, "markdown_cache": "cleared per request",
                "topics": topic_count, "replies": REPLY_COUNT,
                "clients": 1, "requests": len(cold_timings),
                "p50_ms": round(cold_timings[ceil(len(cold_timings) * 0.5) - 1], 2),
                "max_ms": round(cold_timings[-1], 2),
            }))


def explain_read_queries(route, topic_count, captured_queries):
    with connection.cursor() as cursor:
        for index, query in enumerate(captured_queries, start=1):
            sql = query["sql"]
            if not sql.lstrip().upper().startswith("SELECT "):
                continue
            cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}")
            print(json.dumps({
                "route": route, "topics": topic_count,
                "query": index, "plan": cursor.fetchone()[0][0],
            }))


def compare_feed_index(path, topic_count, indexed_response):
    previous = ("discussions", "0003_replyrevision_topicrevision")
    current = ("discussions", "0004_public_feed_index")
    expected_ids = [topic.pk for topic in indexed_response.context["page"]]
    try:
        MigrationExecutor(connection).migrate([previous])
        with CaptureQueriesContext(connection) as queries:
            response = Client().get(path)
        assert response.status_code == 200
        assert [topic.pk for topic in response.context["page"]] == expected_ids
        explain_read_queries("home_without_feed_index", topic_count, queries.captured_queries)
    finally:
        MigrationExecutor(connection).migrate([current])
    with CaptureQueriesContext(connection) as queries:
        response = Client().get(path)
    assert response.status_code == 200
    assert [topic.pk for topic in response.context["page"]] == expected_ids
    explain_read_queries("home_with_feed_index", topic_count, queries.captured_queries)
