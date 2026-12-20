"""{{ name|bird_name }}: a bird's name that shows the bird's photo when the
pointer rests on it (js/effects.js), for names with no link or card of their
own. {{ name|bird_name:sci }} when the scientific name is at hand. A name
LeBird doesn't know stays plain."""
from functools import lru_cache

from django import template
from django.urls import reverse
from django.utils.html import format_html

from birds.directory import all_birds

register = template.Library()


@lru_cache(maxsize=1)
def _scientific_names() -> dict[str, str]:
    names: dict[str, str] = {}
    for b in all_birds():
        for name in b.dataset_names:
            names.setdefault(name.casefold(), b.scientific_name)
    return names


@register.filter
def bird_name(name, sci=""):
    sci = sci or _scientific_names().get(str(name).casefold())
    if not sci:
        return name
    return format_html('<span class="bird-name" data-bird="{}">{}</span>',
                       reverse("birds:species_detail", args=[sci]), name)
