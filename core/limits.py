"""Counting requests, so no visitor can use LeBird up for everyone else, and
LeBird can't use up a free service (core/lookups.py).

The counts have a cache of their own ("limits" in config/settings.py). When
the main cache is full it drops a third of what it holds, whatever that is:
among the birds and photos would go the note that a service has refused
LeBird, and asking it again is what gets an app banned.
"""
import ipaddress
import logging
import time
from functools import wraps

from django.conf import settings
from django.core.cache import caches
from django.http import JsonResponse
from django.shortcuts import render

MINUTE, HOUR, DAY = 60, 3600, 24 * 3600

store = caches["limits"]
logger = logging.getLogger(__name__)
_warned = False


def count(key: str, seconds: int, by: int = 1) -> int:
    """Adds to the key's count for this minute, hour or day, and returns it."""
    return add(f"{key}:{seconds}:{int(time.time() // seconds)}", by, seconds + MINUTE)


def add(key: str, by: int, keep: int) -> int:
    """Adds to a count that's kept for that many seconds from its start, and returns it."""
    store.add(key, 0, keep)
    try:
        return store.incr(key, by)
    except ValueError:   # it ran out between the two
        store.set(key, by, keep)
        return by


def _address(entry: str) -> str | None:
    """An address from X-Forwarded-For, without the port some proxies add
    (Azure App Service sends "203.0.113.5:54321", a new port on every
    connection); None if it isn't an address."""
    entry = entry.strip()
    if entry.startswith("[") and "]" in entry:   # "[2001:db8::1]:443"
        entry = entry[1:entry.index("]")]
    elif entry.count(":") == 1:                  # IPv4 with a port; a bare IPv6 has several colons
        entry = entry.split(":")[0]
    try:
        address = ipaddress.ip_address(entry)
    except ValueError:
        return None
    if address.version == 6 and not address.ipv4_mapped:
        # One home or phone has a whole /64 of these, and can use a new one for every request
        return str(ipaddress.ip_network((address, 64), strict=False).network_address)
    return str(address)


def visitor(request) -> str:
    """Who's asking: the account, or else the visitor's address."""
    return f"user{request.user.pk}" if request.user.is_authenticated else came_from(request)


def came_from(request, warn: bool = True) -> str:
    """The visitor's address. Behind TRUSTED_PROXY_HOPS proxies, that's the entry
    the outermost one added to X-Forwarded-For (entries before it are whatever
    the visitor sent); with none, the header is ignored. An entry that isn't an
    address counts as the connection's, the proxy's, so it can't dodge the limit."""
    hops = max(0, int(getattr(settings, "TRUSTED_PROXY_HOPS", 0)))
    entries = [e.strip() for e in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if e.strip()]
    if hops and len(entries) >= hops:
        address = _address(entries[-hops])
        if address:
            return "ip" + address
    elif hops and warn:
        _warn(hops, len(entries))
    return "ip" + request.META.get("REMOTE_ADDR", "")


def _warn(hops: int, came_through: int) -> None:
    """Once for each worker: a wrong setting here has everyone share one limit."""
    global _warned
    if not _warned:
        _warned = True
        logger.error("TRUSTED_PROXY_HOPS is %s, but a request came through %s, so visitors are being counted as one "
                     "and will all be told to wait. Set it to the number of proxies in front of LeBird.",
                     hops, came_through)


def limited(view):
    """For a view that reads the bird data or asks outside services: each
    visitor gets VISITOR_MINUTE_LIMIT of these a minute and VISITOR_HOUR_LIMIT
    an hour, all of them together. Far more than anyone planning a trip needs,
    and too few for a script to keep the site busy."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        who = visitor(request)
        for seconds, most in ((MINUTE, settings.VISITOR_MINUTE_LIMIT), (HOUR, settings.VISITOR_HOUR_LIMIT)):
            if count(f"visits:{who}", seconds) > most:
                return too_many(request, seconds)
        return view(request, *args, **kwargs)

    wrapper.is_limited = True
    return wrapper


def wants_page(request) -> bool:
    """Whether someone is opening a page, rather than a page's script asking for something."""
    return request.headers.get("Sec-Fetch-Mode") == "navigate" or "text/html" in request.headers.get("Accept", "")


def too_many(request, seconds: int):
    wait = int(seconds - time.time() % seconds) + 1
    if wants_page(request):
        response = render(request, "429.html", {"minutes": max(1, round(wait / 60))}, status=429)
    else:
        response = JsonResponse({"error": "That's a lot of searches at once. Wait a little, then try again."}, status=429)
    response["Retry-After"] = str(wait)
    response["Cache-Control"] = "no-store"
    return response
