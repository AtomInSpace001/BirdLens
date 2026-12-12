import math
import re
from datetime import date

import requests
from django.core.cache import cache

from core.lookups import LookupCache, run_all

INAT_SPECIES_COUNTS_URL = "https://api.inaturalist.org/v1/observations/species_counts"
INAT_TAXA_URL = "https://api.inaturalist.org/v1/taxa"
# The newer API sends only the fields asked for: 70 KB for 30 birds' photos, not 2 MB
INAT_TAXON_PHOTOS_URL = "https://api.inaturalist.org/v2/taxa/"
INAT_TAXON_PHOTOS_FIELDS = "(id:!t,taxon_photos:(photo:(url:!t,license_code:!t,attribution:!t)))"
HEADERS = {"User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"}

# A bird's name, photo and links change rarely; keep them a week
_taxa = LookupCache(ttl=7 * 24 * 3600)

# Licences that let LeBird show a photo with its credit. About a quarter of the
# US birds' main photos on iNaturalist have none ("all rights reserved").
# No-derivatives ones are left out too, as tiles crop their photos. The NC ones
# are for non-commercial use only: drop them if LeBird ever earns money.
USABLE_LICENCES = frozenset({"cc0", "pd", "cc-by", "cc-by-nc", "cc-by-sa", "cc-by-nc-sa"})
PHOTOS_PER_REQUEST = 30          # birds iNaturalist answers for at once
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


def _season_for_month(month: int) -> str:
    for season, months in SEASONS.items():
        if month in months:
            return season
    return "Spring"


def season_for_date(target: date) -> str:
    return _season_for_month(target.month)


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

    today = date.today()
    five_years_ago = today.replace(year=today.year - 5)

    base_params = {
        "lat": lat,
        "lng": lon,
        "radius": radius_km,
        "d1": five_years_ago.isoformat(),
        "d2": today.isoformat(),
        "quality_grade": "research",
        "per_page": 500,
        "iconic_taxa": "Aves",
    }

    resp_all = requests.get(INAT_SPECIES_COUNTS_URL, params=base_params, timeout=20)
    resp_all.raise_for_status()
    all_results = resp_all.json().get("results", [])

    season_months = sorted(SEASONS[season_for_date(target_date)])
    season_params = {**base_params, "month": ",".join(str(m) for m in season_months)}
    resp_season = requests.get(INAT_SPECIES_COUNTS_URL, params=season_params, timeout=20)
    resp_season.raise_for_status()
    season_results = resp_season.json().get("results", [])

    return all_results, season_results


def compute_baseline_score(
    all_results: list[dict],
    season_results: list[dict],
) -> dict[str, float]:
    """
    Compute per-species baseline score from species_counts data.
    Formula: 0.6 * log(1 + count_all) + 0.4 * log(1 + count_season)
    Returns {scientific_name: score}.
    """
    count_all = {
        r["taxon"]["name"]: r["count"]
        for r in all_results
        if r.get("taxon") and r["taxon"].get("name")
    }
    count_season = {
        r["taxon"]["name"]: r["count"]
        for r in season_results
        if r.get("taxon") and r["taxon"].get("name")
    }

    scores: dict[str, float] = {}
    for sci_name, ca in count_all.items():
        cs = count_season.get(sci_name, 0)
        scores[sci_name] = 0.6 * math.log(1 + ca) + 0.4 * math.log(1 + cs)

    return scores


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


def _usable_photo(photos: list[dict | None]) -> dict:
    """The first of these iNaturalist photos that LeBird may show, with its
    credit: {"photo_url", "photo_credit"}, both "" when there's none."""
    for photo in photos:
        if photo and (photo.get("license_code") or "").lower() in USABLE_LICENCES:
            url = photo.get("medium_url") or photo.get("url") or ""
            return {"photo_url": photo_size(url, "medium") or url, "photo_credit": photo_credit(photo.get("attribution"))}
    return {"photo_url": "", "photo_credit": ""}


def _fetch_usable_photos(taxon_ids: list[int]) -> dict[int, dict]:
    response = requests.get(INAT_TAXON_PHOTOS_URL + ",".join(map(str, taxon_ids)),
                            params={"fields": INAT_TAXON_PHOTOS_FIELDS}, headers=HEADERS, timeout=(4, 8))
    response.raise_for_status()
    # In the order iNaturalist's curators put them, best first
    found = {taxon.get("id"): _usable_photo([p.get("photo") for p in taxon.get("taxon_photos") or []])
             for taxon in response.json().get("results") or []}
    return {taxon_id: found.get(taxon_id) or _usable_photo([]) for taxon_id in taxon_ids}


def get_usable_photos(taxon_ids) -> dict[int, dict]:
    """A photo LeBird may show for each of these birds, from all of the bird's
    photos on iNaturalist: {taxon_id: {"photo_url", "photo_credit"}}. Both are
    "" for a bird with none. A bird iNaturalist couldn't be asked about is missing."""
    keys = {f"inat-photo:{taxon_id}": taxon_id for taxon_id in taxon_ids}
    found = {keys[key]: photo for key, photo in cache.get_many(list(keys)).items()}
    missing = sorted(set(keys.values()) - set(found))
    if missing and not cache.get(_PHOTOS_PAUSED):
        batches = [missing[i:i + PHOTOS_PER_REQUEST] for i in range(0, len(missing), PHOTOS_PER_REQUEST)]
        answers = run_all({i: (lambda ids=ids: _fetch_usable_photos(ids)) for i, ids in enumerate(batches)},
                          timeout=10, workers=3)
        for answer in answers.values():
            if answer is None:
                cache.set(_PHOTOS_PAUSED, True, PHOTOS_PAUSE)
            else:
                cache.set_many({f"inat-photo:{taxon_id}": photo for taxon_id, photo in answer.items()}, PHOTOS_TTL)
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
    response = requests.get(INAT_TAXA_URL, params={
        "q": scientific_name, "is_active": "true", "per_page": 10,
    }, headers=HEADERS, timeout=(4, 10))
    response.raise_for_status()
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
