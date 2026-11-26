from django.contrib.sitemaps import Sitemap
from django.contrib.sitemaps import views as sitemap_views
from django.http import Http404
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.discussions.selectors import public_topics
from apps.nodes.selectors import public_nodes
from apps.siteconfig.indexing import indexing_enabled


class NodeSitemap(Sitemap):
    limit = 5000

    def items(self):
        return public_nodes().order_by("pk").values_list("slug", flat=True)

    def location(self, slug):
        return reverse("node-detail", args=[slug])


class TopicSitemap(Sitemap):
    limit = 5000

    def items(self):
        return public_topics().order_by("pk").values_list("pk", flat=True)

    def location(self, topic_id):
        return reverse("topic-detail", args=[topic_id])


SITEMAPS = {"nodes": NodeSitemap, "topics": TopicSitemap}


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
