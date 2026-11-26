import re
from unicodedata import normalize

from django import template

register = template.Library()


@register.filter
def search_title_segments(title, query):
    terms = set(normalize("NFKC", query).split())
    if not terms:
        return [(title, False)]
    # Prefer the longest literal when two query terms start at the same position.
    alternatives = "|".join(re.escape(term) for term in sorted(terms, key=lambda t: (-len(t), t)))
    parts = re.split(f"({alternatives})", title, flags=re.IGNORECASE)
    return [(part, index % 2 == 1) for index, part in enumerate(parts) if part]
