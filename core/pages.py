"""The pages about LeBird itself: privacy, terms, credits, and robots.txt."""
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_safe

# Pages made for each search, and the data behind pages. A search engine that
# opened them all would use up LeBird's share of iNaturalist and the weather.
ROBOTS = """\
User-agent: *
Disallow: /accounts/
Disallow: /admin/
Disallow: /locations/
Disallow: /results/
Disallow: /map/hotspots/
Disallow: /map/seasonal/
Disallow: /migration/moving/
Disallow: /learn/news/
Disallow: /learn/sounds/birds/
Disallow: /learn/sight/birds/
Disallow: /photo-id/model/
Disallow: /species/*/ebird/
Disallow: /species/*/guide/
Disallow: /species/*/photo/
Disallow: /species/*/photos/
Disallow: /species/compare/
Disallow: /species/*/migration/data/
Disallow: /*?
Crawl-delay: 10
"""


@require_safe
@cache_control(public=True, max_age=24 * 3600)
def robots_view(request):
    return HttpResponse(ROBOTS, content_type="text/plain")


def _page(template):
    @require_safe
    def view(request):
        return render(request, template, {"contact": settings.CONTACT_EMAIL})
    return view


privacy_view = _page("about/privacy.html")
terms_view = _page("about/terms.html")
credits_view = _page("about/credits.html")
