import json
from collections import defaultdict
from pathlib import Path

import pytest
from django.test import override_settings

from apps.accounts.models import User
from apps.discussions.models import Topic
from apps.nodes.models import Group, Node
from apps.search.services import search_topics

CORPUS = Path(__file__).with_name("data") / "search_corpus.json"


@pytest.mark.django_db
def test_multilingual_search_corpus():
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    group = Group.objects.create(slug="search", name="Search")
    node = Node.objects.create(group=group, slug="corpus", name="Corpus")
    author = User.objects.create_superuser("index", "index@example.test", "test-password!")
    cases = []
    for entry in corpus:
        fields = {"node": node, "author": author, "title": entry["title"], "body_md": entry["body"]}
        topic = Topic.objects.create(**fields)
        Topic.objects.create(**fields, status=Topic.Status.HIDDEN)
        Topic.objects.create(**fields, is_locked=True)
        for category in ("zh", "en", "tech"):
            cases.extend((category, query, topic.pk) for query in entry[category])
    public_ids = {topic_id for _, _, topic_id in cases}
    scores = defaultdict(list)
    misses = defaultdict(list)
    reference = {}
    for category, query, expected in cases:
        results = list(search_topics(query).values_list("pk", flat=True)[:10])
        reference[query] = results
        assert set(results) <= public_ids, query
        rank = results.index(expected) + 1 if expected in results else None
        scores[category].append(1 / rank if rank else 0)
        if rank is None:
            misses[category].append(query)
    assert {category: len(values) for category, values in scores.items()} == {
        "zh": 40, "en": 30, "tech": 30,
    }
    for category, values in sorted(scores.items()):
        hits = sum(value > 0 for value in values)
        score = sum(values)
        # Keep the measured fixture baseline; release thresholds require reviewed real data.
        baseline = {"en": 20, "tech": 26, "zh": 30}[category]
        assert hits >= baseline, (category, misses[category])
        assert score >= baseline, (category, score / len(values))
        print(
            f"{category} hits@10={hits}/{len(values)} "
            f"MRR@10={score / len(values):.3f} misses={misses[category]}"
        )
    for query in ("%_", "线", "missing.example.test", "\x00"):
        assert not search_topics(query).exists()
        reference[query] = []
    with override_settings(
        SEARCH_PROVIDER="apps.search.providers.PostgreSQLTrigramSearchProvider",
    ):
        for query, expected in reference.items():
            assert list(search_topics(query).values_list("pk", flat=True)[:10]) == expected, query
