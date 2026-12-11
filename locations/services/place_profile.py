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
from datetime import date
from urllib.parse import quote

import requests

from core.lookups import LookupCache, run_all
from locations.services.geocoder import HEADERS as NOMINATIM_HEADERS
from sightings.services import park_checklists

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
    r"\b(golf|softball|baseball|stadium|sports|trust land|patented|disposals?|office|undedicated"
    # An agency's holdings across a whole state, such as "Washington State Department of
    # Natural Resources (WADNR) State Resource Management Area": not one place to go
    r"|department of)\b",
    re.IGNORECASE,
)
OPEN_ACCESS = {"OA", "RA"}  # open, restricted; not closed (XA) or unknown (UK)
MAX_LANDS = 6
# A place spread over many parcels (a wildlife area complex, say) can have its biggest
# parcel's centre far away. Prefer a parcel centred inside the search; failing that, take
# the biggest one's centre only if it's this close to the search's edge.
CENTRE_SLACK_KM = 25
# How closely outlines follow a place's edge, in degrees (about 50 m). Coarser outlines
# shrink or erase small parks, and their checklists with them.
OUTLINE_DETAIL = 0.0005
# PAD-US covers these, but the eBird checklist data is the lower 48 only: their
# parks get no checklist count rather than a false zero
OUTSIDE_CHECKLIST_DATA = {"AK", "HI", "PR", "VI", "GU", "AS", "MP"}

# Each part's answers by (part, place), with a pause after a failure
_lookups = LookupCache()


class SourceError(Exception):
    """A service failed or answered with something unusable."""


def _get_json(url, params=None, headers=HEADERS, timeout=TIMEOUT):
    response = requests.get(url, params=params, headers=headers, timeout=timeout)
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


def _km_away(lat, lon, point_lat, point_lon):
    """Rough distance in km between the search's centre and a point, fine at these scales."""
    dy = (point_lat - lat) * KM_PER_DEGREE
    dx = (point_lon - lon) * KM_PER_DEGREE * math.cos(math.radians(lat))
    return math.hypot(dx, dy)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _public_lands(lat, lon, radius_km):
    """The parks and refuges in the search, best first. Each keeps "_names", the
    PAD-US names of all its parcels, for _land_outlines to ask about."""
    data = _get_json(PUBLIC_LANDS_URL, {
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "distance": radius_km,
        "units": "esriSRUnit_Kilometer",
        "outFields": "Unit_Nm,Des_Tp,GIS_Acres,Pub_Access,State_Nm",
        "orderByFields": "GIS_Acres DESC",
        "resultRecordCount": 100,
        "returnGeometry": "false",
        # Each parcel's centre, so a place can be searched from the list
        "returnCentroid": "true",
        "outSR": 4326,
        "f": "json",
    })
    features = data.get("features")
    if features is None:
        raise SourceError("no features in public lands answer")

    lands = {}  # by tidied name, in the order of each place's largest parcel
    for feature in features:  # largest first
        a = feature.get("attributes") or {}
        kind = (a.get("Des_Tp") or "").upper()
        access = (a.get("Pub_Access") or "").upper()
        original = a.get("Unit_Nm") or ""
        raw_name = " ".join(original.split())
        if (kind not in LAND_TYPES or access not in OPEN_ACCESS
                or SKIP_NAME_WORDS.search(raw_name)):
            continue
        name = _land_name(raw_name, kind)
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        if not key:
            continue
        centre = feature.get("centroid") or {}
        y, x = centre.get("y"), centre.get("x")
        away = _km_away(lat, lon, y, x) if _number(y) and _number(x) else None
        land = lands.get(key)
        if land is None:  # the place's largest parcel names its kind, access, state and size
            state = (a.get("State_Nm") or "").strip().upper()
            land = lands[key] = {
                "name": name,
                "type": LAND_TYPES[kind],
                "restricted": access == "RA",
                # Two-letter state, so a map search finds this park and not a namesake
                "state": state if re.fullmatch(r"[A-Z]{2}", state) else None,
                "lat": None,
                "lon": None,
                # Spread far past the search (a wildlife area complex, a national forest):
                # its name covers parts elsewhere too, so a map should open at its part here
                "spread": away is None or away > radius_km + CENTRE_SLACK_KM,
                "_rank": (a.get("GIS_Acres") or 0) * (WILD_BOOST if kind in WILD_TYPES else 1),
                "_away": None,
                "_names": set(),
            }
            if away is not None and away <= radius_km + CENTRE_SLACK_KM:
                land.update(lat=round(y, 5), lon=round(x, 5), _away=away)
        elif away is not None and away <= radius_km and (land["_away"] is None or land["_away"] > radius_km):
            # A smaller parcel of the same place, centred inside the search: better to point at
            land.update(lat=round(y, 5), lon=round(x, 5), _away=away)
        land["_names"].add(original)
    ranked = sorted(lands.values(), key=lambda land: land["_rank"], reverse=True)[:MAX_LANDS]
    return [{k: v for k, v in land.items() if k not in ("_rank", "_away")} for land in ranked]


def _land_outlines(lat, lon, radius_km, wanted, timeout):
    """The outlines of the places in `wanted` ((key, PAD-US names) pairs): every
    parcel of theirs that reaches into the search, as {key: [parcel, ...]}, each
    parcel a list of rings of [lon, lat] points. Raises if the service fails."""
    key_of = {original: key for key, names in wanted for original in names}
    quoted = ", ".join("'" + name.replace("'", "''") + "'" for name in sorted(key_of))
    data = _get_json(PUBLIC_LANDS_URL, {
        "where": f"Unit_Nm IN ({quoted})",
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "distance": radius_km,
        "units": "esriSRUnit_Kilometer",
        "outFields": "Unit_Nm",
        "returnGeometry": "true",
        "maxAllowableOffset": OUTLINE_DETAIL,
        "geometryPrecision": 4,
        "outSR": 4326,
        "f": "json",
    }, timeout=timeout)
    outlines = {}
    for feature in data.get("features") or []:
        if not isinstance(feature, dict):
            continue
        key = key_of.get((feature.get("attributes") or {}).get("Unit_Nm"))
        geometry = feature.get("geometry")
        if key is None or not isinstance(geometry, dict):
            continue
        rings = [ring for ring in geometry.get("rings") or [] if isinstance(ring, list)]
        if rings:
            outlines.setdefault(key, []).append(rings)
    return outlines


def _pieces_near(parcels, lat, lon, radius_km):
    """The parts of a place's outline that reach into the search. PAD-US keeps a
    wildlife area complex as one record whose pieces can lie in different
    counties; checklists 80 km away say nothing about this trip. An outer ring is
    kept when its box comes within the search, and a hole goes with the outer
    ring around it, so land the place doesn't own stays out."""
    near = []
    for rings in parcels:
        boxes = []
        for ring in rings:
            box, twice_area = _ring_box(ring)
            if box is not None:
                boxes.append((ring, box, twice_area < 0))   # Esri outer rings run clockwise
        outers = [box for _, box, outer in boxes if outer and _box_km_away(lat, lon, box) <= radius_km]
        kept = []
        for ring, box, outer in boxes:
            if box in outers if outer else any(_box_within(box, o) for o in outers):
                kept.append(ring)
        if kept:
            near.append(kept)
    return near


def _ring_box(ring):
    """A ring's ((west, south), (east, north)) and twice its signed area, or
    (None, 0) if it isn't a usable ring."""
    if not isinstance(ring, list) or len(ring) < 4:
        return None, 0
    points = []
    for vertex in ring:
        if not isinstance(vertex, (list, tuple)) or len(vertex) < 2 or not (_number(vertex[0]) and _number(vertex[1])):
            return None, 0
        points.append((float(vertex[0]), float(vertex[1])))
    twice_area = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]))
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return ((min(xs), min(ys)), (max(xs), max(ys))), twice_area


def _box_km_away(lat, lon, box):
    """How far the search's centre is from the nearest edge of a box (0 inside it)."""
    (west, south), (east, north) = box
    return _km_away(lat, lon, min(max(lat, south), north), min(max(lon, west), east))


def _box_within(inner, outer):
    return (outer[0][0] <= inner[0][0] and outer[0][1] <= inner[0][1]
            and inner[1][0] <= outer[1][0] and inner[1][1] <= outer[1][1])


def _outline_point(parcels, lat, lon, radius_km):
    """PAD-US gives no centre for some places, and only a far one for others. For
    those, the middle of the biggest piece of their outline inside the search, so
    "Find birds here" can still search them. None if no piece is inside."""
    best_area, best = 0, None
    for rings in parcels:
        for ring in rings:
            point, area = _ring_middle(ring)
            if point is None or _km_away(lat, lon, *point) > radius_km:
                continue
            if area > best_area:
                best_area, best = area, point
    return None if best is None else (round(best[0], 5), round(best[1], 5))


def _ring_middle(ring):
    """A point inside an outer ring of [lon, lat] points, and the ring's size (in
    square degrees, only for comparing rings). (None, 0) for a hole or anything
    unusable. A ring whose centre falls outside it (a crescent, say) gives its
    corner nearest that centre instead."""
    if not isinstance(ring, list) or len(ring) < 4:
        return None, 0
    points = []
    for vertex in ring:
        if not isinstance(vertex, (list, tuple)) or len(vertex) < 2 or not (_number(vertex[0]) and _number(vertex[1])):
            return None, 0
        points.append((float(vertex[0]), float(vertex[1])))
    twice_area = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]):
        cross = x0 * y1 - x1 * y0
        twice_area += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    # Esri draws outer rings clockwise, which gives a negative area here; holes
    # (often private land the park surrounds) run the other way and are skipped.
    if twice_area > -1e-12:
        return None, 0
    x, y = cx / (3 * twice_area), cy / (3 * twice_area)
    if not _inside(x, y, points):
        x, y = min(points, key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2)
    return (y, x), -twice_area / 2


def _inside(x, y, points):
    """Whether (x, y) is inside the ring, by counting edge crossings."""
    inside = False
    for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


def _public_lands_with_details(lat, lon, radius_km, circle, deadline, day=None):
    """The public lands, with a point found for any that PAD-US gave none and, for
    a day, how many eBird checklists each got in the four weeks around it
    ("checklists", None where it can't be counted).

    Outlines are asked for every place when there's checklist data to count with,
    and otherwise only for places that need a point. They're their own lookup,
    cached and backed off on their own, and only asked while there's time left: a
    slow answer costs the points and counts, never the list."""
    lands = _lookups.lookup(("public_lands", circle), _public_lands, lat, lon, radius_km)
    if lands is None:
        return None
    counting = day is not None and park_checklists.available()
    wanted = tuple((land["name"], tuple(sorted(land["_names"]))) for land in lands
                   if counting or land["lat"] is None)
    outlines = {}
    left = deadline - time.monotonic()
    if wanted and left > 2:
        outlines = _lookups.lookup(("land_outlines", circle, counting), _land_outlines, lat, lon, radius_km,
                                   wanted, (min(TIMEOUT[0], left), left)) or {}
    counts = None
    if counting and outlines:
        weeks = tuple(park_checklists.window_weeks(day))
        near = {name: _pieces_near(parcels, lat, lon, radius_km) for name, parcels in outlines.items()}
        counts = _lookups.lookup(("land_checklists", circle, weeks), park_checklists.count_checklists,
                                 {name: pieces for name, pieces in near.items() if pieces}, day)
    out = []
    for land in lands:
        name, state = land["name"], land["state"]
        land = {k: v for k, v in land.items() if not k.startswith("_")}
        if land["lat"] is None and name in outlines:
            point = _outline_point(outlines[name], lat, lon, radius_km)
            if point:
                land["lat"], land["lon"] = point
        land["checklists"] = (counts.get(name) if counts is not None and state
                              and state not in OUTSIDE_CHECKLIST_DATA else None)
        out.append(land)
    return out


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


def get_place_profile(lat: float, lon: float, radius_km: int, day: date | None = None) -> dict:
    """Everything the results page says about a place. Parts that could not
    be looked up are None (public_lands is an empty list when there are none).
    With a day, each public land also says how many eBird checklists it got in
    the four weeks around it."""
    point = (round(lat, 3), round(lon, 3))
    circle = point + (radius_km,)

    deadline = time.monotonic() + OVERALL_TIMEOUT - 1

    def job(source, key, fn, *args):
        return lambda: _lookups.lookup((source, key), fn, *args)

    return run_all({
        "land_cover": job("land_cover", circle, _land_cover, lat, lon, radius_km),
        "terrain": job("terrain", circle, _terrain, lat, lon, radius_km),
        "region": job("region", point, _region, lat, lon),
        # Not cached as one: it caches its two lookups itself
        "public_lands": lambda: _public_lands_with_details(lat, lon, radius_km, circle, deadline, day),
        "overview": job("overview", point, _overview, lat, lon),
    }, timeout=OVERALL_TIMEOUT)
