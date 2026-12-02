from functools import lru_cache
from urllib.parse import urlsplit

from django import template
from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt

register = template.Library()


class DiscussionMarkdown(MarkdownIt):
    def validateLink(self, url):
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        return (
            parts.scheme in {"http", "https"} and bool(parts.hostname)
            and parts.username is None and super().validateLink(url)
        )


def _render_link_open(self, tokens, idx, options, env):
    tokens[idx].attrSet("rel", "nofollow ugc")
    return self.renderToken(tokens, idx, options, env)


_renderer = DiscussionMarkdown("commonmark", {"html": False, "maxNesting": 20}).disable("image")
_renderer.add_render_rule("link_open", _render_link_open)
_render_short = lru_cache(maxsize=256)(_renderer.render)


@register.filter
def discussion_markdown(text):
    # The view resolves visibility before rendering. Cache only the pure transformation.
    source = str(text)
    render = _render_short if len(source) <= 4096 else _renderer.render
    return mark_safe(render(source))
