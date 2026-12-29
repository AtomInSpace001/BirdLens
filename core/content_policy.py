"""What LeBird's pages may load, and from where: their Content-Security-Policy header.

If someone ever got a script of theirs into a page, in a bird's name or a photo's
credit, the browser would refuse to run it: a script has to be one of LeBird's own
files, or carry the page's nonce, a random word made for each answer. So:

- every inline <script> in a template says nonce="{{ csp_nonce }}";
- no onclick="…" in the markup: add a listener in a script instead;
- a new outside site for photos, sounds, maps or data goes in the lists below, or
  the browser won't load it. core/tests/test_content_policy.py and the browser
  checks (birds/tests/test_page_checks.py) fail on what the policy would block.
"""
from django.utils.csp import CSP

PHOTOS = ["https://static.inaturalist.org", "https://inaturalist-open-data.s3.amazonaws.com"]
SOUNDS = ["https://xeno-canto.org", "https://*.xeno-canto.org", "https://static.inaturalist.org"]
MAPS = ["https://tiles.stadiamaps.com", "https://basemap.nationalmap.gov"]
DATA = ["https://en.wikipedia.org"]


def _each(*sites):
    return list(dict.fromkeys(sites))


POLICY = {
    "default-src": [CSP.NONE],
    "script-src": [CSP.SELF, CSP.NONCE],
    # style="…" is all over the maps, the charts and Leaflet, and can't run anything
    "style-src": [CSP.SELF, CSP.UNSAFE_INLINE],
    "font-src": [CSP.SELF],
    "img-src": _each(CSP.SELF, "data:", "blob:", *PHOTOS, *MAPS),
    "media-src": _each(CSP.SELF, *SOUNDS),
    # Photos and sounds too: a trip's page keeps copies of them, and its worker
    # (static/js/trip-worker.js) asks for everything the page does
    "connect-src": _each(CSP.SELF, *DATA, *MAPS, *PHOTOS, *SOUNDS),
    # MapLibre draws its maps in workers made from a blob: URL
    "worker-src": [CSP.SELF, "blob:"],
    "manifest-src": [CSP.SELF],
    # Signing in with Google sends a form that ends up there
    "form-action": [CSP.SELF, "https://accounts.google.com"],
    "base-uri": [CSP.NONE],
    "frame-ancestors": [CSP.NONE],
}

# Photo ID's sort page runs the bird models in the browser: WebAssembly, started from
# a script it hands to its workers as a blob: URL
WITH_MODELS = {
    **POLICY,
    "script-src": [*POLICY["script-src"], CSP.WASM_UNSAFE_EVAL, "blob:"],
    "connect-src": [*POLICY["connect-src"], "blob:"],
}
