import re
from functools import lru_cache
from urllib.parse import urlsplit

from django import template
from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt

register = template.Library()

_KIND_BADGE_MAP = {
    "DISCUSSION": None,
    "BENCHMARK": ("测评", "badge-tech"),
    "ROUTE": ("线路/探针", "badge-tech"),
    "GUIDE": ("教程", "badge-guide"),
    "HELP": ("求助", "badge-help"),
    "TRADE_SELL": ("出售", "badge-sell"),
    "TRADE_BUY": ("求购", "badge-buy"),
    "TRADE_GROUP": ("拼车", "badge-group"),
}

_STATUS_BADGE_MAP = {
    "OPEN": None,
    "IN_PROGRESS": ("交易中", "badge-progress"),
    "COMPLETED": ("已成交", "badge-done"),
    "SOLVED": ("已解决", "badge-solved"),
}

_MD_STRIP_RE = re.compile(
    r"(```[\s\S]*?```|`([^`]*)`|!\[[^\]]*\]\([^)]*\)|"
    r"\[([^\]]+)\]\([^)]*\)|[#>*_~|-]+)"
)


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


@register.filter
def topic_kind_badge(kind):
    item = _KIND_BADGE_MAP.get(kind)
    if not item:
        return None
    return {"label": item[0], "css_class": item[1]}


@register.filter
def topic_status_badge(status):
    item = _STATUS_BADGE_MAP.get(status)
    if not item:
        return None
    return {"label": item[0], "css_class": item[1]}


@register.filter
def plain_excerpt(text, limit=140):
    raw = str(text or "")
    cleaned = _MD_STRIP_RE.sub(lambda m: m.group(2) or m.group(3) or " ", raw)
    collapsed = " ".join(cleaned.split())
    limit = int(limit)
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit].rstrip() + "…"


_LEVEL_NAMES = {
    0: "见习",
    1: "萌新",
    2: "正式",
    3: "活跃",
    4: "资深",
    5: "核心",
    6: "元老",
}


@register.filter
def avatar_tone(user_id):
    try:
        return int(user_id) % 8
    except (TypeError, ValueError):
        return 0


@register.filter
def avatar_initial(username):
    text = str(username or "?").strip()
    return text[0].upper() if text else "?"


@register.filter
def user_level(user):
    if user is None:
        return 0
    wallet = getattr(user, "economy_wallet", None)
    if wallet is not None:
        return wallet.level
    return 0


@register.filter
def level_title(level):
    try:
        return _LEVEL_NAMES.get(int(level), "见习")
    except (TypeError, ValueError):
        return "见习"


@register.filter
def read_perm_badge(topic):
    perm = getattr(topic, "read_permission", "PUBLIC")
    if perm == "LOGIN":
        return {"label": "登录可见", "css_class": "badge-perm"}
    if perm == "REPLY":
        return {"label": "回复可见", "css_class": "badge-perm"}
    if perm == "LEVEL":
        lvl = getattr(topic, "min_read_level", 1) or 1
        return {"label": f"Lv.{lvl}+", "css_class": "badge-perm"}
    return None


@register.filter
def dict_get(mapping, key):
    if isinstance(mapping, dict):
        return mapping.get(key, 0)
    return 0

