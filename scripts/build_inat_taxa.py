"""Write birds/data/inat_taxa.json: each bird on LeBird's US list and its
iNaturalist taxon number, so a card can ask iNaturalist for the bird's photo
directly, even where nobody has posted the bird nearby.

    venv/Scripts/python.exe scripts/build_inat_taxa.py

Most birds come from one list of every bird seen in the US on iNaturalist (a
few requests). The rest are asked for by name, one a second. A name
iNaturalist knows by another (a recent split or rename) takes the number of
the bird iNaturalist uses now. Run it again when birds/data/us_birds.json changes.
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
US_BIRDS = ROOT / "birds" / "data" / "us_birds.json"
OUT = ROOT / "birds" / "data" / "inat_taxa.json"
API = "https://api.inaturalist.org/v1/"
USER_AGENT = "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"
UNITED_STATES = 1   # iNaturalist's place number


def get(path: str, **params) -> dict:
    url = API + path + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        answer = json.load(response)
    time.sleep(1)   # iNaturalist asks for about one request a second
    return answer


def us_names() -> list[str]:
    families = json.loads(US_BIRDS.read_text(encoding="utf-8"))["families"]
    return [scientific for info in families.values() for _, scientific in info["species"]]


def seen_in_the_us() -> dict[str, int]:
    """{name: taxon number} for every bird with an observation in the US."""
    found, page = {}, 1
    while True:
        answer = get("observations/species_counts", place_id=UNITED_STATES, iconic_taxa="Aves",
                     per_page=500, page=page)
        for result in answer.get("results") or []:
            taxon = result.get("taxon") or {}
            if taxon.get("name") and taxon.get("id"):
                found[taxon["name"]] = taxon["id"]
        if page * 500 >= answer.get("total_results", 0):
            return found
        page += 1


def by_name(name: str) -> int | None:
    """The bird's taxon number, or the number of the bird iNaturalist now files it under."""
    for taxon in get("taxa", q=name, per_page=30).get("results") or []:
        if (taxon.get("name") or "").lower() != name.lower() or taxon.get("iconic_taxon_name") != "Aves":
            continue
        if taxon.get("is_active", True):
            return taxon["id"]
        current = taxon.get("current_synonymous_taxon_ids") or []
        if len(current) == 1:
            return current[0]
    return None


def main() -> int:
    names = us_names()
    seen = seen_in_the_us()
    taxa, missing = {}, []
    for name in names:
        number = seen.get(name) or by_name(name)
        if number:
            taxa[name] = number
        else:
            missing.append(name)
    OUT.write_text(json.dumps({
        "built": date.today().isoformat(),
        "source": "iNaturalist taxon numbers (api.inaturalist.org) for the birds in us_birds.json",
        "missing": missing,
        "taxa": dict(sorted(taxa.items())),
    }, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(taxa)} of {len(names)} birds; no taxon for {len(missing)}: {', '.join(missing)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
