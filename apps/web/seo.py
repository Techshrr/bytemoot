from __future__ import annotations

from django.contrib.sitemaps import Sitemap
from django.contrib.sitemaps import views as sitemap_views
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.discussions.models import Reply, Topic
from apps.discussions.selectors import public_topics
from apps.nodes.selectors import public_nodes
from apps.siteconfig.indexing import indexing_enabled
from apps.web.context_processors import load_site_context
from apps.web.templatetags.discussion_text import plain_excerpt


class NodeSitemap(Sitemap):
    limit = 5000
    changefreq = "daily"
    priority = 0.7

    def items(self):
        return public_nodes().order_by("pk").values_list("slug", flat=True)

    def location(self, slug):
        return reverse("node-detail", args=[slug])


class TopicSitemap(Sitemap):
    limit = 5000
    changefreq = "daily"
    priority = 0.8

    def items(self):
        return list(
            public_topics()
            .filter(read_permission=Topic.ReadPermission.PUBLIC)
            .select_related(None)
            .order_by("pk")
            .only("pk", "last_activity_at")
        )

    def location(self, topic):
        return reverse("topic-detail", args=[topic.pk])

    def lastmod(self, topic):
        return topic.last_activity_at


class StaticPagesSitemap(Sitemap):
    changefreq = "daily"
    priority = 0.6

    def items(self):
        return [
            "home",
            "node-directory",
            "featured-topics",
            "lottery-hub",
            "escrow-hub",
            "partners-directory",
            "about",
            "terms",
            "privacy",
        ]

    def location(self, route_name):
        return reverse(route_name)


SITEMAPS = {
    "pages": StaticPagesSitemap,
    "nodes": NodeSitemap,
    "topics": TopicSitemap,
}


@require_safe
@never_cache
def sitemap_index(request):
    if not indexing_enabled():
        raise Http404()
    return sitemap_views.index(request, SITEMAPS, sitemap_url_name="sitemap-section")


@require_safe
@never_cache
def sitemap_section(request, section):
    if not indexing_enabled():
        raise Http404()
    return sitemap_views.sitemap(request, SITEMAPS, section=section)


def build_website_jsonld(request, site):
    home_url = request.build_absolute_uri(reverse("home"))
    search_url = request.build_absolute_uri(reverse("search"))
    site_name = getattr(site, "site_name", "ByteMoot") or "ByteMoot"
    site_desc = getattr(site, "site_description", "技术讨论社区") or "技术讨论社区"
    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "name": site_name,
                "url": home_url,
                "description": site_desc,
            },
            {
                "@type": "WebSite",
                "name": site_name,
                "url": home_url,
                "description": site_desc,
                "inLanguage": "zh-CN",
                "potentialAction": {
                    "@type": "SearchAction",
                    "target": f"{search_url}?q={{search_term_string}}",
                    "query-input": "required name=search_term_string",
                },
            },
        ],
    }


def build_node_jsonld(request, node):
    home_url = request.build_absolute_uri(reverse("home"))
    nodes_url = request.build_absolute_uri(reverse("node-directory"))
    node_url = request.build_absolute_uri(reverse("node-detail", args=[node.slug]))
    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "首页", "item": home_url},
                    {"@type": "ListItem", "position": 2, "name": "节点", "item": nodes_url},
                    {"@type": "ListItem", "position": 3, "name": node.name, "item": node_url},
                ],
            },
            {
                "@type": "CollectionPage",
                "name": node.name,
                "url": node_url,
                "description": node.description or f"{node.name} 节点公开讨论主题列表",
                "inLanguage": "zh-CN",
            },
        ],
    }


def build_topic_jsonld(request, topic, replies_page, reply_feed_counts, can_view_content):
    home_url = request.build_absolute_uri(reverse("home"))
    node_url = request.build_absolute_uri(reverse("node-detail", args=[topic.node.slug]))
    topic_url = request.build_absolute_uri(reverse("topic-detail", args=[topic.pk]))

    author_name = "匿名用户" if topic.author.status == "CLOSED" else topic.author.username
    author_obj = {"@type": "Person", "name": author_name}
    if topic.author.status != "CLOSED":
        author_obj["url"] = request.build_absolute_uri(
            reverse("member-profile", args=[topic.author_id])
        )

    is_public_text = topic.read_permission == Topic.ReadPermission.PUBLIC and can_view_content
    posting = {
        "@type": "DiscussionForumPosting",
        "@id": topic_url,
        "url": topic_url,
        "headline": topic.title,
        "articleSection": topic.node.name,
        "datePublished": topic.created_at.isoformat(),
        "dateModified": topic.last_activity_at.isoformat(),
        "author": author_obj,
        "inLanguage": "zh-CN",
        "interactionStatistic": {
            "@type": "InteractionCounter",
            "interactionType": "https://schema.org/CommentAction",
            "userInteractionCount": topic.reply_count,
        },
    }
    if is_public_text:
        posting["text"] = plain_excerpt(topic.body_md, limit=800)
        comments = []
        for reply in list(replies_page)[:10]:
            r_author_name = (
                "匿名用户" if reply.author.status == "CLOSED" else reply.author.username
            )
            r_author = {"@type": "Person", "name": r_author_name}
            if reply.author.status != "CLOSED":
                r_author["url"] = request.build_absolute_uri(
                    reverse("member-profile", args=[reply.author_id])
                )
            comment_entry = {
                "@type": "Comment",
                "url": f"{topic_url}#reply-{reply.pk}",
                "text": plain_excerpt(reply.body_md, limit=300),
                "dateCreated": reply.created_at.isoformat(),
                "author": r_author,
            }
            feeds = reply_feed_counts.get(reply.pk, 0) if reply_feed_counts else 0
            if feeds:
                comment_entry["interactionStatistic"] = {
                    "@type": "InteractionCounter",
                    "interactionType": "https://schema.org/LikeAction",
                    "userInteractionCount": feeds,
                }
            comments.append(comment_entry)
        if comments:
            posting["comment"] = comments

    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "首页", "item": home_url},
                    {"@type": "ListItem", "position": 2, "name": topic.node.name, "item": node_url},
                    {"@type": "ListItem", "position": 3, "name": topic.title, "item": topic_url},
                ],
            },
            posting,
        ],
    }


def build_profile_jsonld(request, member, topic_count, reply_count):
    if member.status == "CLOSED":
        return None
    profile_url = request.build_absolute_uri(reverse("member-profile", args=[member.pk]))
    display_name = getattr(getattr(member, "profile", None), "display_name", "") or member.username
    return {
        "@context": "https://schema.org",
        "@type": "ProfilePage",
        "url": profile_url,
        "dateCreated": member.date_joined.isoformat(),
        "mainEntity": {
            "@type": "Person",
            "name": display_name,
            "alternateName": member.username,
            "url": profile_url,
            "interactionStatistic": [
                {
                    "@type": "InteractionCounter",
                    "interactionType": "https://schema.org/WriteAction",
                    "userInteractionCount": topic_count + reply_count,
                }
            ],
        },
    }


@require_safe
@never_cache
def llms_txt(request):
    """Structured GEO discovery document following the /llms.txt convention."""
    if not indexing_enabled():
        raise Http404()
    site = load_site_context()
    home_url = request.build_absolute_uri(reverse("home"))
    full_url = request.build_absolute_uri(reverse("llms-full-txt"))
    rss_url = request.build_absolute_uri(reverse("rss-feed"))
    sitemap_url = request.build_absolute_uri(reverse("sitemap-index"))

    nodes = list(
        public_nodes()
        .only("slug", "name", "description")
        .order_by("group__sort_order", "sort_order", "pk")[:40]
    )
    topics = list(
        public_topics()
        .filter(read_permission=Topic.ReadPermission.PUBLIC)
        .select_related("node", "author")
        .only(
            "pk", "title", "kind", "body_md", "reply_count", "last_activity_at",
            "node__name", "author__username", "author__status",
        )
        .order_by("-last_activity_at", "-pk")[:25]
    )

    lines = [
        f"# {site.site_name}",
        "",
        f"> {site.site_description}",
        "",
        "## Canonical Routes & Feeds",
        f"- Home: {home_url}",
        f"- Full Public Digest (GEO): {full_url}",
        f"- RSS Feed (Public only): {rss_url}",
        f"- XML Sitemap Index: {sitemap_url}",
        "- Canonical URLs: `/t/{id}` (topic), `/go/{slug}` (node), `/u/{id}` (profile)",
        "- Scope: only `PUBLIC` threads appear; `LOGIN`/`REPLY`/`LEVEL` posts are excluded.",
        "",
        "## Public Nodes",
    ]
    for node in nodes:
        n_url = request.build_absolute_uri(reverse("node-detail", args=[node.slug]))
        desc = f": {node.description}" if node.description else ""
        lines.append(f"- [{node.name}]({n_url}){desc}")

    lines.extend(["", "## Recent Public Discussions"])
    for topic in topics:
        t_url = request.build_absolute_uri(reverse("topic-detail", args=[topic.pk]))
        excerpt = plain_excerpt(topic.body_md, limit=120)
        lines.append(
            f"- [{topic.title}]({t_url}) — 节点: {topic.node.name}"
            f" · 回复: {topic.reply_count} · 摘要: {excerpt}"
        )

    return HttpResponse("\n".join(lines) + "\n", content_type="text/markdown; charset=utf-8")


@require_safe
@never_cache
def llms_full_txt(request):
    """Curated full-text GEO feed of recent PUBLIC threads (no gated or hidden content)."""
    if not indexing_enabled():
        raise Http404()
    site = load_site_context()
    topics = list(
        public_topics()
        .filter(read_permission=Topic.ReadPermission.PUBLIC)
        .select_related("node", "author")
        .only(
            "pk", "title", "kind", "resolution_status", "body_md",
            "reply_count", "created_at", "last_activity_at",
            "node__slug", "node__name", "author__username", "author__status",
        )
        .order_by("-last_activity_at", "-pk")[:20]
    )
    topic_ids = [t.pk for t in topics]
    top_replies = {}
    if topic_ids:
        for reply in (
            Reply.objects.filter(topic_id__in=topic_ids, status=Topic.Status.PUBLISHED)
            .select_related("author")
            .only("pk", "topic_id", "floor_no", "body_md", "author__username", "author__status")
            .order_by("topic_id", "floor_no")
        ):
            top_replies.setdefault(reply.topic_id, reply)

    lines = [
        f"# {site.site_name} — Public Full Digest",
        "",
        f"> Curated public discussions ({len(topics)} recent `PUBLIC` topics). "
        "Private/gated threads are excluded.",
        "",
    ]
    for topic in topics:
        t_url = request.build_absolute_uri(reverse("topic-detail", args=[topic.pk]))
        author = "已注销用户" if topic.author.status == "CLOSED" else topic.author.username
        published = topic.created_at.strftime("%Y-%m-%d")
        lines.extend(
            [
                f"## [{topic.title}]({t_url})",
                f"- Node: {topic.node.name} (`/go/{topic.node.slug}`) | Author: {author} "
                f"| Published: {published} | Replies: {topic.reply_count}",
                "",
                topic.body_md.strip(),
                "",
            ]
        )
        first_reply = top_replies.get(topic.pk)
        if first_reply is not None:
            r_author = (
                "已注销用户"
                if first_reply.author.status == "CLOSED"
                else first_reply.author.username
            )
            lines.extend(
                [
                    f"### Reply #{first_reply.floor_no} by {r_author}",
                    first_reply.body_md.strip(),
                    "",
                ]
            )
        lines.append("---")
        lines.append("")

    return HttpResponse("\n".join(lines), content_type="text/markdown; charset=utf-8")
