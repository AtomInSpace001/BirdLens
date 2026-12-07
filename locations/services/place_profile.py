"""What a place is like: its land cover, terrain, region, public lands and a
short overview, for the "About this place" section of the results page.

Each part comes from a different free service and is looked up at the same
time as the others. A part whose service fails or is slow is left out (None);
the rest still come back.
"""
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date
from urllib.parse import quote

import requests

from locations.services.geocoder import HEADERS as NOMINATIM_HEADERS

LAND_COVER_URL = (
    "https://ic.imagery1.arcgis.com/arcgis/rest/services/"
    "Sentinel2_10m_LandCover/ImageServer/computeHistograms"
)
ELEVATION_URL = "https://api.open-meteo.com/v1/elevation"
# A hosted copy of the EPA's Level III ecoregions. The EPA's own server
# (geodata.epa.gov) answers the same query but can take 20 seconds.
ECOREGION_URL = (
    "https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/"
    "Level_III_Ecoregions_in_the_US_v1/FeatureServer/0/query"
)
PUBLIC_LANDS_URL = (
    "https://services.arcgis.com/v01gqwM5QqNysAAi/arcgis/rest/services/"
    "Fee_Managers_PADUS/FeatureServer/0/query"
)
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
WIKIPEDIA_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/"

HEADERS = {"User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"}
TIMEOUT = (4, 10)          # seconds to connect, seconds to answer
OVERALL_TIMEOUT = 14       # longest the whole profile waits for its parts
FAILURE_BACKOFF_SECONDS = 10 * 60
KM_PER_DEGREE = 111.32
M_TO_FT = 3.28084

# ── Land cover ───────────────────────────────────────────────────────────────

# Impact Observatory's land-cover classes, in words a visitor would use.
# Class 10 is cloud, which says nothing about the ground, so it is skipped.
LAND_CLASSES = {
    1: ("water", "Open water"),
    2: ("trees", "Forest and woods"),
    4: ("wetland", "Marsh and wetland"),
    5: ("crops", "Farmland"),
    7: ("built", "Towns and roads"),
    8: ("bare", "Bare ground and sand"),
    9: ("snow", "Snow and ice"),
    11: ("grass", "Grassland and scrub"),
}
MIN_SHARE = 2  # percent; smaller classes are folded into "Other"
PIXELS_ACROSS = 400

# ── Terrain ──────────────────────────────────────────────────────────────────

# (highest minus lowest point in metres, below which, word)
RELIEF_WORDS = [(30, "Flat"), (100, "Gently rolling"), (300, "Hilly")]
STEEP_WORD = "Mountainous"
SEA_LEVEL_M = 15

# ── Region ───────────────────────────────────────────────────────────────────

# The broadest ecoregions, written to sit after "part of".
LEVEL_ONE_NAMES = {
    "ARCTIC CORDILLERA": "the Arctic Cordillera",
    "TUNDRA": "the tundra",
    "TAIGA": "the taiga",
    "HUDSON PLAIN": "the Hudson Plain",
    "NORTHERN FORESTS": "the northern forests",
    "NORTHWESTERN FORESTED MOUNTAINS": "the northwestern forested mountains",
    "MARINE WEST COAST FOREST": "the marine west coast forest",
    "EASTERN TEMPERATE FORESTS": "the eastern temperate forests",
    "GREAT PLAINS": "the Great Plains",
    "NORTH AMERICAN DESERTS": "the North American deserts",
    "MEDITERRANEAN CALIFORNIA": "Mediterranean California",
    "SOUTHERN SEMIARID HIGHLANDS": "the southern semiarid highlands",
    "TEMPERATE SIERRAS": "the temperate sierras",
    "TROPICAL DRY FORESTS": "the tropical dry forests",
    "TROPICAL WET FORESTS": "the tropical wet forests",
}

# ── Public lands ─────────────────────────────────────────────────────────────

# PAD-US designation types (Des_Tp) a visitor can go to, in plain words.
# Anything else (military land, trust land, agency field offices, private
# stadiums) is left out.
LAND_TYPES = {
    "NP": "National park",
    "NM": "National monument",
    "NWR": "National wildlife refuge",
    "NF": "National forest",
    "NG": "National grassland",
    "NRA": "National recreation area",
    "NCA": "National conservation area",
    "NLS": "National lakeshore or seashore",
    "NSBV": "National scenic or wild river",
    "WA": "Wilderness area",
    "WSA": "Wilderness study area",
    "SP": "State park",
    "SREC": "State recreation area",
    "SCA": "State conservation land",
    "SRMA": "State conservation land",
    "SW": "State wilderness",
    "SHCA": "State historic site",
    "SF": "State forest",
    "LP": "Local park",
    "LREC": "Local recreation area",
    "LCA": "Local conservation land",
    "LHCA": "Local historic site",
    "PCON": "Private nature preserve",
}
# Wilder places rank as if they were this many times bigger than a town park.
WILD_TYPES = {
    "NP", "NM", "NWR", "NF", "NG", "NRA", "NCA", "NLS", "NSBV", "WA", "WSA",
    "SP", "SCA", "SRMA", "SW", "SF", "LCA", "PCON",
}
WILD_BOOST = 5
# Names that mark land a photographer has no reason to visit.
SKIP_NAME_WORDS = re.compile(
    r"\b(golf|softball|baseball|stadium|sports|trust land|patented|disposals?|office|undedicated)\b",
    re.IGNORECASE,
)
OPEN_ACCESS = {"OA", "RA"}  # open, restricted; not closed (XA) or unknown (UK)
MAX_LANDS = 6

_cache: dict[tuple, object] = {}
_failed_at: dict[tuple, float] = {}


class SourceError(Exception):
    """A service failed or answered with something unusable."""


def _get_json(url, params=None, headers=HEADERS):
    response = requests.get(url, params=params, headers=headers, timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if isinstance(data, dict) and data.get("error"):
        raise SourceError(str(data["error"])[:200])
    return data


def _circle(lat, lon, radius_km, n):
    """n points evenly spaced on a circle around (lat, lon)."""
    dlat = radius_km / KM_PER_DEGREE
    dlon = radius_km / (KM_PER_DEGREE * max(math.cos(math.radians(lat)), 0.01))
    return [
        (lat + dlat * math.cos(2 * math.pi * i / n), lon + dlon * math.sin(2 * math.pi * i / n))
        for i in range(n)
    ]


def _whole_percents(shares: dict) -> dict:
    """Round shares to whole percents that still add up to 100
    (largest remainder first)."""
    total = sum(shares.values())
    exact = {k: 100 * v / total for k, v in shares.items()}
    whole = {k: math.floor(v) for k, v in exact.items()}
    short = 100 - sum(whole.values())
    for k in sorted(exact, key=lambda k: exact[k] - whole[k], reverse=True)[:short]:
        whole[k] += 1
    return whole


def _land_cover(lat, lon, radius_km):
    ring = [[p_lon, p_lat] for p_lat, p_lon in _circle(lat, lon, radius_km, 32)]
    ring.append(ring[0])
    geometry = {"rings": [ring], "spatialReference": {"wkid": 4326}}
    pixel = 2 * radius_km / KM_PER_DEGREE / PIXELS_ACROSS
    # Maps are made once a year; last year's is the newest complete one.
    for year in (date.today().year - 1, date.today().year - 2):
        mid_year_ms = int(time.mktime(date(year, 7, 1).timetuple()) * 1000)
        data = _get_json(LAND_COVER_URL, {
            "f": "json",
            "geometry": json.dumps(geometry),
            "geometryType": "esriGeometryPolygon",
            "pixelSize": json.dumps({"x": pixel, "y": pixel, "spatialReference": {"wkid": 4326}}),
            "time": str(mid_year_ms),
        })
        histograms = data.get("histograms") or []
        if not histograms:
            continue
        h = histograms[0]
        counts = h.get("counts") or []
        step = (h["max"] - h["min"]) / h["size"]
        pixels = {}
        for i, count in enumerate(counts):
            value = round(h["min"] + (i + 0.5) * step)
            if count and value in LAND_CLASSES:
                pixels[value] = pixels.get(value, 0) + count
        if not pixels:
            continue
        percents = _whole_percents(pixels)
        parts, other = [], 0
        for value, percent in percents.items():
            if percent < MIN_SHARE:
                other += percent
            else:
                key, label = LAND_CLASSES[value]
                parts.append({"key": key, "label": label, "percent": percent})
        parts.sort(key=lambda p: p["percent"], reverse=True)
        if other:
            parts.append({"key": "other", "label": "Other", "percent": other})
        return {"year": year, "parts": parts}
    return None


def _terrain(lat, lon, radius_km):
    points = [(lat, lon)] + _circle(lat, lon, radius_km, 8) + _circle(lat, lon, radius_km / 2, 8)
    data = _get_json(ELEVATION_URL, {
        "latitude": ",".join(f"{p[0]:.5f}" for p in points),
        "longitude": ",".join(f"{p[1]:.5f}" for p in points),
    })
    heights = [h for h in data.get("elevation") or [] if h is not None]
    if len(heights) != len(points):
        raise SourceError("elevation missing for some points")
    centre, low, high = heights[0], min(heights), max(heights)
    relief = high - low
    word = next((w for limit, w in RELIEF_WORDS if relief < limit), STEEP_WORD)

    def ft(m):
        return int(round(m * M_TO_FT, -1))  # nearest 10 ft

    where = "near sea level" if centre < SEA_LEVEL_M else f"about {ft(centre):,} ft above sea level"
    return {
        "word": word,
        "centre_ft": ft(centre),
        "low_ft": ft(low),
        "high_ft": ft(high),
        "text": f"{word}, {where}, with ground from {ft(low):,} to {ft(high):,} ft across your search area",
    }


def _region(lat, lon):
    data = _get_json(ECOREGION_URL, {
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "US_L3NAME,NA_L1NAME",
        "returnGeometry": "false",
        "f": "json",
    })
    features = data.get("features")
    if features is None:
        raise SourceError("no features in ecoregion answer")
    if not features:
        return None  # outside the lower 48
    attrs = features[0].get("attributes") or {}
    name = (attrs.get("US_L3NAME") or "").strip()
    if not name:
        return None
    broad = (attrs.get("NA_L1NAME") or "").strip().upper()
    part_of = LEVEL_ONE_NAMES.get(broad, f"the {broad.lower()}" if broad else "")
    return {
        "name": name,
        "part_of": part_of,
        "text": f"{name}, part of {part_of}" if part_of else name,
    }


def _public_lands(lat, lon, radius_km):
    data = _get_json(PUBLIC_LANDS_URL, {
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "distance": radius_km,
        "units": "esriSRUnit_Kilometer",
        "outFields": "Unit_Nm,Des_Tp,GIS_Acres,Pub_Access",
        "orderByFields": "GIS_Acres DESC",
        "resultRecordCount": 100,
        "returnGeometry": "false",
        "f": "json",
    })
    features = data.get("features")
    if features is None:
        raise SourceError("no features in public lands answer")
    lands, seen = [], set()
    for feature in features:  # largest first
        a = feature.get("attributes") or {}
        kind = (a.get("Des_Tp") or "").upper()
        access = (a.get("Pub_Access") or "").upper()
        raw_name = " ".join((a.get("Unit_Nm") or "").split())
        if (kind not in LAND_TYPES or access not in OPEN_ACCESS
                or SKIP_NAME_WORDS.search(raw_name)):
            continue
        name = _land_name(raw_name, kind)
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        if not key or key in seen:
            continue  # unnamed, or another parcel of a place already listed
        seen.add(key)
        lands.append({
            "name": name,
            "type": LAND_TYPES[kind],
            "restricted": access == "RA",
            "rank": (a.get("GIS_Acres") or 0) * (WILD_BOOST if kind in WILD_TYPES else 1),
        })
    lands.sort(key=lambda land: land["rank"], reverse=True)
    return [{k: v for k, v in land.items() if k != "rank"} for land in lands[:MAX_LANDS]]


def _land_name(name, kind):
    if name.lower() in {"unknown", "none", "n/a", "park"}:
        return ""
    # Chicago lists its parks as "Lincoln (Abraham)": show "Lincoln Park".
    named_for = re.fullmatch(r"([A-Z][\w.']*(?: [A-Z][\w.']*)*) \([^)]*\)", name)
    if kind == "LP" and named_for and "park" not in name.lower():
        return f"{named_for.group(1)} Park"
    # Parcel codes such as "Open Space - Silverbell (Rp531, 531)".
    return re.sub(r"\s*\([^)]*\d[^)]*\)$", "", name)


_SENTENCE_END = re.compile(r"(?<!\bSt\.)(?<!\bMt\.)(?<!\bFt\.)(?<=[.!?])\s+(?=[A-Z])")


def _first_sentences(text, n=2):
    return " ".join(_SENTENCE_END.split(text.strip())[:n])


def _overview(lat, lon):
    # The town first; out in the country, the county.
    tag = None
    for i, zoom in enumerate((10, 8)):
        if i:
            time.sleep(1)  # Nominatim allows one request a second
        place = _get_json(NOMINATIM_REVERSE_URL, {
            "lat": lat, "lon": lon, "zoom": zoom, "format": "jsonv2", "extratags": 1,
        }, headers=NOMINATIM_HEADERS)
        tag = ((place or {}).get("extratags") or {}).get("wikipedia")
        if tag:
            break
    if not tag or not tag.startswith("en:"):
        return None
    title = tag[3:].strip()
    page = _get_json(WIKIPEDIA_SUMMARY_URL + quote(title.replace(" ", "_"), safe=""))
    if page.get("type") == "disambiguation" or not page.get("extract"):
        return None
    return {
        "title": page.get("title") or title,
        "text": _first_sentences(page["extract"]),
        "url": ((page.get("content_urls") or {}).get("desktop") or {}).get("page")
        or "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_")),
    }


def _lookup(source, key, fn, *args):
    """Run one lookup with its own cache and failure backoff.
    Returns its answer, or None if it failed."""
    cache_key = (source, key)
    if cache_key in _cache:
        return _cache[cache_key]
    failed = _failed_at.get(cache_key)
    if failed is not None and time.monotonic() - failed < FAILURE_BACKOFF_SECONDS:
        return None
    try:
        result = fn(*args)
    except Exception:
        _failed_at[cache_key] = time.monotonic()
        return None
    _cache[cache_key] = result
    _failed_at.pop(cache_key, None)
    return result


def get_place_profile(lat: float, lon: float, radius_km: int) -> dict:
    """Everything the results page says about a place. Parts that could not
    be looked up are None (public_lands is an empty list when there are none)."""
    point = (round(lat, 3), round(lon, 3))
    circle = point + (radius_km,)
    jobs = {
        "land_cover": ("land_cover", circle, _land_cover, lat, lon, radius_km),
        "terrain": ("terrain", circle, _terrain, lat, lon, radius_km),
        "region": ("region", point, _region, lat, lon),
        "public_lands": ("public_lands", circle, _public_lands, lat, lon, radius_km),
        "overview": ("overview", point, _overview, lat, lon),
    }
    pool = ThreadPoolExecutor(max_workers=len(jobs))
    try:
        futures = {name: pool.submit(_lookup, *job) for name, job in jobs.items()}
        wait(futures.values(), timeout=OVERALL_TIMEOUT)
        return {
            name: future.result() if future.done() else None
            for name, future in futures.items()
        }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
