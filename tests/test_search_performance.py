import json
import os
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from time import perf_counter

import pytest
from django.core.paginator import Paginator
from django.db import connection, connections
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.discussions.models import Topic
from apps.nodes.models import Group, Node
from apps.search.services import search_topics

QUERIES = ("标记词", "IPv6 双栈", "probe-09137", "unknown.example.test")
TOPICS = 10_000
WORKERS = 4
REQUESTS_PER_WORKER = 24


def _sample_queries(worker):
    samples = []
    try:
        connection.ensure_connection()
        for index in range(REQUESTS_PER_WORKER):
            query = QUERIES[(index + worker) % len(QUERIES)]
            started = perf_counter()
            page = Paginator(search_topics(query), 30).get_page(1)
            results = list(page)
            samples.append((query, 1000 * (perf_counter() - started)))
            assert bool(results) == (query != "unknown.example.test")
    finally:
        connections.close_all()
    return samples


@pytest.mark.skipif(os.environ.get("BYTEMOOT_SEARCH_BENCH") != "1", reason="opt-in benchmark")
@pytest.mark.django_db(transaction=True)
def test_search_performance_baseline():
    group = Group.objects.create(slug="bench", name="Benchmark")
    node = Node.objects.create(group=group, slug="search-bench", name="IPv6")
    author = User.objects.create_superuser("bench", "bench@example.test", "test-password!")
    Topic.objects.bulk_create(
        [
            Topic(
                node=node, author=author, title=f"probe-{index:05}",
                body_md=("标记词 " if index % 10 == 0 else "")
                + "模拟 IPv6 双栈测试与网关配置。Synthetic topic about networking. " * 12,
            )
            for index in range(TOPICS)
        ],
        batch_size=500,
    )
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE discussions_topic")
    _benchmark("reference")
    if os.environ.get("BYTEMOOT_SEARCH_TRIGRAM") == "1":
        with connection.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
            cursor.execute(
                "CREATE INDEX bench_topic_title_trgm ON discussions_topic "
                "USING gin (upper(title) gin_trgm_ops)"
            )
            cursor.execute(
                "CREATE INDEX bench_topic_body_trgm ON discussions_topic "
                "USING gin (upper(body_md) gin_trgm_ops)"
            )
            cursor.execute("ANALYZE discussions_topic")
        with override_settings(
            SEARCH_PROVIDER="apps.search.providers.PostgreSQLTrigramSearchProvider",
        ):
            _benchmark("trigram")


def _benchmark(variant):
    for query in QUERIES:
        list(Paginator(search_topics(query), 30).get_page(1))
    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        batches = executor.map(_sample_queries, range(WORKERS))
        measurements = [measurement for batch in batches for measurement in batch]
    samples = sorted(value for _, value in measurements)
    percentiles = {
        f"p{p}_ms": round(samples[ceil(p * len(samples) / 100) - 1], 2)
        for p in (50, 95, 99)
    }
    dimensions = {
        "variant": variant, "topics": TOPICS, "clients": WORKERS, "queries": len(samples),
    }
    print(json.dumps(dimensions | percentiles))
    max_p95_ms = float(os.environ.get("BYTEMOOT_SEARCH_MAX_P95_MS", "2000"))
    assert percentiles["p95_ms"] <= max_p95_ms, (
        f"Search {variant} p95={percentiles['p95_ms']}ms exceeded {max_p95_ms}ms"
    )
    for query in QUERIES:
        timings = sorted(value for sampled, value in measurements if sampled == query)
        print(json.dumps({
            "variant": variant, "query": query, "requests": len(timings),
            "p95_ms": round(timings[ceil(0.95 * len(timings)) - 1], 2),
        }, ensure_ascii=False))
    for query in ("IPv6 双栈", "probe-09137"):
        with CaptureQueriesContext(connection) as captured:
            list(Paginator(search_topics(query), 30).get_page(1))
        with connection.cursor() as cursor:
            for index, statement in enumerate(captured.captured_queries, start=1):
                cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {statement['sql']}")
                print(json.dumps({
                    "variant": variant, "query": query, "sql_position": index,
                    "plan": cursor.fetchone()[0][0],
                }))
