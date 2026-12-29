"""{% block_again "title" %}: what a page put in a block of base.html, a second time.
Django lets a template use each block once, and a page's title goes both in its tab and
in the card shown with a link to it.

A template built-in (see TEMPLATES in config/settings.py), so it needs no {% load %}.
"""
from django import template
from django.template.loader_tags import BLOCK_CONTEXT_KEY
from django.utils.safestring import mark_safe

register = template.Library()


@register.simple_tag(takes_context=True)
def block_again(context, name, without=""):
    """without: an ending to leave off, such as the site's name."""
    blocks = context.render_context.get(BLOCK_CONTEXT_KEY)
    block = blocks and blocks.get_block(name)
    said = block.render(context) if block else ""
    return mark_safe(said.strip().removesuffix(without))   # the block has escaped what's in it already
