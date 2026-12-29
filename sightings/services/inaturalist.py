import math
import re
from datetime import date

from django.core.cache import cache

from core.lookups import LookupCache, ask, run_all

INAT_SPECIES_COUNTS_URL = "https://api.inaturalist.org/v1/observations/species_counts"
INAT_TAXA_URL = "https://api.inaturalist.org/v1/taxa"
# The newer API sends only the fields asked for: 70 KB for 30 birds' photos, not 2 MB
INAT_TAXON_PHOTOS_URL = "https://api.inaturalist.org/v2/taxa/"
INAT_TAXON_PHOTOS_FIELDS = "(id:!t,taxon_photos:(photo:(url:!t,license_code:!t,attribution:!t)))"

# A bird's name, photo and links change rarely; keep them a week
_taxa = LookupCache(ttl=7 * 24 * 3600)

# Licences that let LeBird show a photo with its credit. About a quarter of the
# US birds' main photos on iNaturalist have none ("all rights reserved").
# No-derivatives ones are left out too, as tiles crop their photos. The NC ones
# are for non-commercial use only: drop them if LeBird ever earns money.
USABLE_LICENCES = frozenset({"cc0", "pd", "cc-by", "cc-by-nc", "cc-by-sa", "cc-by-nc-sa"})
PHOTOS_PER_REQUEST = 30          # birds iNaturalist answers for at once
PHOTOS_PER_BIRD = 4              # the most a bird's card steps through (static/js/card-photos.js)
PHOTOS_TTL = 7 * 24 * 3600
PHOTOS_PAUSE = 2 * 60            # after a failure, before asking again
_PHOTOS_PAUSED = "inat-photos-paused"

SEASONS = {
    "Winter": {12, 1, 2},
    "Spring": {3, 4, 5},
    "Summer": {6, 7, 8},
    "Fall": {9, 10, 11},
}


# iNaturalist serves each photo at fixed sizes, named in its URL: square (75 px),
# small (240), medium (500), large (1024) and original (up to 2048)
_PHOTO_SIZE = re.compile(r"/(square|small|medium|large|original)\.(jpe?g|png|gif)(\?|$)", re.I)


def photo_size(url: str, size: str) -> str:
    """The same iNaturalist photo at another size ("large" for a big picture);
    "" for a URL that isn't one of iNaturalist's sized photos."""
    if not url or not _PHOTO_SIZE.search(url):
        return ""
    return _PHOTO_SIZE.sub(lambda m: f"/{size}.{m.group(2)}{m.group(3)}", url, count=1)


def photo_page(url: str) -> str:
    """An iNaturalist photo's own page, with its photographer and licence; ""
    for a URL that isn't one of iNaturalist's photos."""
    found = re.search(r"//[^/]*inaturalist[^/]*/photos/(\d+)/", url or "")
    return f"https://www.inaturalist.org/photos/{found.group(1)}" if found else ""


def season_for_date(target: date) -> str:
    return next(season for season, months in SEASONS.items() if target.month in months)


def species_counts(lat: float, lon: float, radius_km: int, per_page: int = 500, **more) -> list[dict]:
    """Each bird's research-grade observations near a place in the last five
    years: [{"count": int, "taxon": {...}}], the most observed first. more:
    other conditions, such as month. Raises requests.RequestException on failure."""
    today = date.today()
    try:
        since = today.replace(year=today.year - 5)
    except ValueError:                              # February 29
        since = date(today.year - 5, 2, 28)
    return ask(INAT_SPECIES_COUNTS_URL, params={
        "lat": lat,
        "lng": lon,
        "radius": radius_km,
        "d1": since.isoformat(),
        "d2": today.isoformat(),
        "quality_grade": "research",
        "per_page": per_page,
        "iconic_taxa": "Aves",
        **more,
    }, timeout=20).json().get("results", [])


def fetch_species_counts(
    lat: float,
    lon: float,
    radius_km: int = 25,
    target_date: date | None = None,
) -> tuple[list[dict], list[dict]]:
    """
    Fetch per-species observation counts from iNaturalist using the species_counts endpoint.
    Returns (all_time_results, season_results), each a list of {"count": int, "taxon": {...}}.

    Uses two API calls: one for the full 5-year window and one filtered to the season
    containing target_date (defaults to today). This lets callers ask "what would I
    expect to see if I visit in January?" rather than always using the current season.
    """
    if target_date is None:
        target_date = date.today()

    months = sorted(SEASONS[season_for_date(target_date)])
    return (species_counts(lat, lon, radius_km),
            species_counts(lat, lon, radius_km, month=",".join(str(m) for m in months)))


def compute_baseline_score(
    all_results: list[dict],
    season_results: list[dict],
) -> dict[str, float]:
    """
    Compute per-species baseline score from species_counts data.
    Formula: 0.6 * log(1 + count_all) + 0.4 * log(1 + count_season)
    Returns {scientific_name: score}.
    """
    count_all, count_season = (
        {r["taxon"]["name"]: r["count"] for r in results if r.get("taxon") and r["taxon"].get("name")}
        for results in (all_results, season_results)
    )
    return {
        sci_name: 0.6 * math.log(1 + count) + 0.4 * math.log(1 + count_season.get(sci_name, 0))
        for sci_name, count in count_all.items()
    }


def get_inat_metadata(all_results: list[dict]) -> dict[str, dict]:
    """
    Extract per-species metadata from species_counts results.
    Uses taxon.default_photo.medium_url for photos, where its licence allows;
    add_usable_photos finds another photo for the rest.
    Returns {scientific_name: {"common_name", "photo_url", "photo_credit", "taxon_id",
    "local_count", "wikipedia_url"}}
    """
    metadata: dict[str, dict] = {}

    for result in all_results:
        taxon = result.get("taxon") or {}
        sci_name = taxon.get("name", "")
        if not sci_name:
            continue

        metadata[sci_name] = {
            "common_name": taxon.get("preferred_common_name", ""),
            **_usable_photo([taxon.get("default_photo")]),
            "taxon_id": taxon.get("id"),
            "local_count": result.get("count", 0),
            "wikipedia_url": taxon.get("wikipedia_url", ""),
        }

    return metadata


def usable_photos(photos: list[dict | None], most: int = PHOTOS_PER_BIRD) -> list[dict]:
    """Up to most of these iNaturalist photos that LeBird may show, each with
    its credit: [{"photo_url", "photo_credit"}], in the order given."""
    usable = []
    for photo in photos:
        if len(usable) == most:
            break
        if photo and (photo.get("license_code") or "").lower() in USABLE_LICENCES:
            url = photo.get("medium_url") or photo.get("url") or ""
            usable.append({"photo_url": photo_size(url, "medium") or url, "photo_credit": photo_credit(photo.get("attribution"))})
    return usable


def _usable_photo(photos: list[dict | None]) -> dict:
    """The first of these iNaturalist photos that LeBird may show, with its
    credit: {"photo_url", "photo_credit"}, both "" when there's none."""
    return (usable_photos(photos, 1) or [{"photo_url": "", "photo_credit": ""}])[0]


def fetch_usable_photos(taxon_ids: list[int], most: int = PHOTOS_PER_BIRD) -> dict[int, list[dict]]:
    """Asks iNaturalist for up to most usable photos of each of these birds, [] for one with none."""
    response = ask(INAT_TAXON_PHOTOS_URL + ",".join(map(str, taxon_ids)),
                   params={"fields": INAT_TAXON_PHOTOS_FIELDS}, timeout=(4, 8))
    # In the order iNaturalist's curators put them, best first
    found = {taxon.get("id"): usable_photos([p.get("photo") for p in taxon.get("taxon_photos") or []], most)
             for taxon in response.json().get("results") or []}
    return {taxon_id: found.get(taxon_id, []) for taxon_id in taxon_ids}


def get_usable_photos(taxon_ids) -> dict[int, dict]:
    """A photo LeBird may show for each of these birds, from all of the bird's
    photos on iNaturalist: {taxon_id: {"photo_url", "photo_credit"}}. Both are
    "" for a bird with none. A bird iNaturalist couldn't be asked about is missing."""
    return {taxon_id: (photos or [{"photo_url": "", "photo_credit": ""}])[0]
            for taxon_id, photos in get_photo_lists(taxon_ids).items()}


def get_bird_photos(taxon_id: int) -> list[dict] | None:
    """The photos a bird's card steps through: up to PHOTOS_PER_BIRD that
    LeBird may show, iNaturalist's curators' best first, as [{"photo_url",
    "photo_credit"}]. None when iNaturalist couldn't be asked."""
    return get_photo_lists([taxon_id]).get(taxon_id)


def get_photo_lists(taxon_ids) -> dict[int, list[dict]]:
    """Each bird's usable photos, up to PHOTOS_PER_BIRD, best first, [] for
    one with none, kept for PHOTOS_TTL. A bird iNaturalist couldn't be asked
    about is missing, and for PHOTOS_PAUSE none is asked about."""
    keys = {f"inat-photos:{taxon_id}": taxon_id for taxon_id in taxon_ids}
    found = {keys[key]: photo for key, photo in cache.get_many(list(keys)).items()}
    missing = sorted(set(keys.values()) - set(found))
    if missing and not cache.get(_PHOTOS_PAUSED):
        batches = [missing[i:i + PHOTOS_PER_REQUEST] for i in range(0, len(missing), PHOTOS_PER_REQUEST)]
        answers = run_all({i: (lambda ids=ids: fetch_usable_photos(ids)) for i, ids in enumerate(batches)},
                          timeout=10, workers=3)
        for answer in answers.values():
            if answer is None:
                cache.set(_PHOTOS_PAUSED, True, PHOTOS_PAUSE)
            else:
                cache.set_many({f"inat-photos:{taxon_id}": photos for taxon_id, photos in answer.items()}, PHOTOS_TTL)
                found.update(answer)
    return found


def add_usable_photos(metadata: dict[str, dict]) -> bool:
    """Give the birds in get_inat_metadata's answer that have no photo one that
    LeBird may show. False if iNaturalist couldn't be asked about some of them."""
    wanted = {m["taxon_id"]: m for m in metadata.values() if m["taxon_id"] and not m["photo_url"]}
    found = get_usable_photos(wanted)
    for taxon_id, photo in found.items():
        wanted[taxon_id].update(photo)
    return len(found) == len(wanted)


def get_taxon_profile(scientific_name: str) -> dict | None:
    """A bird's iNaturalist name, photo and links, for its page when there's
    no search to take them from: {"taxon_id", "common_name", "photo_url",
    "photo_credit", "wikipedia_url"}, or None if iNaturalist has no bird by
    that name or can't be reached."""
    profile = _taxa.lookup(scientific_name, _taxon_profile, scientific_name)
    if profile and profile["taxon_id"] and not profile["photo_url"]:
        profile = {**profile, **get_usable_photos([profile["taxon_id"]]).get(profile["taxon_id"], {})}
    return profile


def photo_credit(attribution: str) -> str:
    """iNaturalist's attribution for a photo, short enough to sit beside it:
    "(c) Ann Lee, some rights reserved (CC BY-NC), uploaded by Ann Lee" is
    "© Ann Lee (CC BY-NC)"."""
    credit = (attribution or "").strip()
    if credit.lower().startswith("(c)"):
        # It names the photographer, so who uploaded it isn't needed as well
        credit = "\u00a9" + re.sub(r",\s*uploaded by .*$", "", credit[3:], flags=re.I)
    # The name first, as in every other credit
    credit = re.sub(r"^no rights reserved,\s*uploaded by (.+)$", r"\1, no rights reserved", credit, flags=re.I)
    credit = re.sub(r"^photo credit:?\s+", "", credit, flags=re.I).replace(", no known copyright restrictions (", " (")
    return re.sub(r",\s*(all|some) rights reserved", "", credit, flags=re.I).strip()


def _taxon_profile(scientific_name: str) -> dict | None:
    response = ask(INAT_TAXA_URL, params={"q": scientific_name, "is_active": "true", "per_page": 10})
    wanted = scientific_name.strip().lower()
    for taxon in response.json().get("results") or []:
        if (taxon.get("name") or "").lower() == wanted and taxon.get("iconic_taxon_name") == "Aves":
            return {
                "taxon_id": taxon.get("id"),
                "common_name": taxon.get("preferred_common_name") or "",
                **_usable_photo([taxon.get("default_photo")]),
                "wikipedia_url": taxon.get("wikipedia_url") or "",
            }
    return None
