import json
import re
from datetime import timedelta
from functools import lru_cache
from urllib.parse import urlsplit

from django import template
from django.templatetags.static import static
from django.utils import timezone
from django.utils.html import escape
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
    "PROMO": ("推广", "badge-promo"),
    "LOTTERY": ("抽奖", "badge-lottery"),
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


@register.simple_tag
def json_ld(payload):
    """Render an escaped JSON-LD <script> block safe for HTML inclusion."""
    if not payload:
        return ""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    escaped = (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    return mark_safe(f'<script type="application/ld+json">{escaped}</script>')


_ICON_NAME_RE = re.compile(r"^[a-z0-9-]+$")


@register.simple_tag
def icon(name, size=15, cls=""):
    """Render a crisp Lucide SVG sprite <use> icon without external CDNs."""
    clean_name = str(name or "").strip()
    if not _ICON_NAME_RE.match(clean_name):
        return ""
    try:
        px = max(10, min(int(size), 48))
    except (TypeError, ValueError):
        px = 15
    extra = f" {escape(str(cls).strip())}" if cls else ""
    href = f"{static('web/icons.svg')}#i-{clean_name}"
    return mark_safe(
        f'<svg class="icon{extra}" width="{px}" height="{px}" aria-hidden="true">'
        f'<use href="{href}"></use></svg>'
    )


@register.filter
def topic_lottery_badge(topic):
    """Return lottery status badge from pre-fetched relation without causing extra SQL."""
    lottery = topic._state.fields_cache.get("lottery")
    if lottery is None:
        return None
    if lottery.status == "DRAWN":
        return {"label": "已开奖", "css_class": "badge-done"}
    if lottery.status == "CANCELLED":
        return {"label": "抽奖取消", "css_class": "badge-done"}
    return {"label": f"抽 {lottery.winner_count} 份", "css_class": "badge-lottery"}


@register.filter
def avatar_seed(user):
    if user is None:
        return 0
    profile = getattr(user, "profile", None)
    if profile is not None:
        return getattr(profile, "avatar_seed", 0) or 0
    return 0


@register.filter
def level_tier(level):
    try:
        lvl = int(level)
    except (TypeError, ValueError):
        return "tier-0"
    if lvl >= 5:
        return "tier-5"
    if lvl >= 4:
        return "tier-4"
    if lvl >= 3:
        return "tier-3"
    if lvl >= 1:
        return "tier-1"
    return "tier-0"


@register.filter
def relative_zh(dt):
    if dt is None:
        return ""
    now = timezone.now()
    delta = now - dt
    if delta < timedelta(minutes=1):
        return "刚刚"
    if delta < timedelta(hours=1):
        return f"{int(delta.total_seconds() // 60)} 分钟前"
    if delta < timedelta(days=1):
        return f"{int(delta.total_seconds() // 3600)} 小时前"
    if delta < timedelta(days=7):
        return f"{delta.days} 天前"
    return timezone.localtime(dt).strftime("%Y-%m-%d")

