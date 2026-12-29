"""The small line icons the site repeats, drawn from one place: {% icon "check" %}.

A template built-in (see TEMPLATES in config/settings.py), so it needs no {% load %}.
Each is decoration beside words that say the same, so screen readers skip it.
"""

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

_SVG = '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">%s</svg>'
_LINE = 'stroke="currentColor" stroke-width="1.5"'
_ICONS = {
    "check": '<path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2"'
             ' stroke-linecap="round" stroke-linejoin="round"/>',
    "bookmark": f'<path d="M4.5 2.75h7v10.5L8 10.75l-3.5 2.5z" fill="none" {_LINE} stroke-linejoin="round"/>',
    "bookmark-filled": f'<path d="M4.5 2.75h7v10.5L8 10.75l-3.5 2.5z" fill="currentColor" {_LINE} stroke-linejoin="round"/>',
    "plus": f'<path d="M8 3v10M3 8h10" fill="none" {_LINE} stroke-linecap="round"/>',
    "calendar": f'<path d="M2.75 4h10.5v9.25H2.75zM2.75 7h10.5M5.5 2.5v3M10.5 2.5v3" fill="none" {_LINE}'
                ' stroke-linecap="round" stroke-linejoin="round"/>',
    "person": f'<circle cx="8" cy="5.5" r="2.75" fill="none" {_LINE}/>'
              f'<path d="M2.75 14c.6-2.9 2.7-4.5 5.25-4.5s4.65 1.6 5.25 4.5" fill="none" {_LINE} stroke-linecap="round"/>',
    "camera": f'<path d="M2 5.25h2.75L6 3.5h4l1.25 1.75H14v7.5H2z" fill="none" {_LINE} stroke-linejoin="round"/>'
              f'<circle cx="8" cy="8.75" r="2.25" fill="none" {_LINE}/>',
}


@register.simple_tag
def icon(name):
    """The icon as inline SVG. On one line, so it also fits in a script's string."""
    return mark_safe(_SVG % _ICONS[name])
