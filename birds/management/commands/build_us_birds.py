"""Rebuild birds/data/us_birds.json: every US bird species, grouped by family.

BirdLens sorts birds into groups (raptors, shorebirds, ...) by their family,
so a name can't put a bird in the wrong group (Greater Yellowlegs contains
"owl"). Run this after eBird's yearly taxonomy update, then run the tests:
they fail if a new family needs a group decided.

    python manage.py build_us_birds

Needs EBIRD_API_KEY.
"""
import json
from datetime import date

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from birds.utils import US_BIRDS_PATH

API = "https://api.ebird.org/v2"


class Command(BaseCommand):
    help = "Rebuild birds/data/us_birds.json (US bird species by family) from the eBird API."

    def handle(self, *args, **options):
        if not settings.EBIRD_API_KEY:
            raise CommandError("Set EBIRD_API_KEY first.")
        headers = {"X-eBirdApiToken": settings.EBIRD_API_KEY}
        codes = set(requests.get(f"{API}/product/spplist/US", headers=headers, timeout=60).json())
        taxonomy = requests.get(f"{API}/ref/taxonomy/ebird", headers=headers,
                                params={"fmt": "json"}, timeout=120).json()

        families: dict[str, dict] = {}
        for taxon in taxonomy:
            if taxon.get("speciesCode") in codes and taxon.get("category") == "species":
                family = families.setdefault(taxon["familySciName"], {
                    "name": taxon["familyComName"], "order": taxon["order"], "species": [],
                })
                family["species"].append([taxon["comName"], taxon["sciName"]])

        # One species per line, so taxonomy updates read well in a diff
        lines = ["{", f'  "built": "{date.today().isoformat()}",',
                 '  "source": "eBird taxonomy and US species list (api.ebird.org)",', '  "families": {']
        for i, (name, family) in enumerate(sorted(families.items())):
            lines.append(f'    {json.dumps(name)}: {{"name": {json.dumps(family["name"])}, '
                         f'"order": {json.dumps(family["order"])}, "species": [')
            species = sorted(family["species"])
            lines += [f"      {json.dumps(s, ensure_ascii=False)}{',' if j < len(species) - 1 else ''}"
                      for j, s in enumerate(species)]
            lines.append("    ]}" + ("," if i < len(families) - 1 else ""))
        lines += ["  }", "}", ""]
        US_BIRDS_PATH.write_text("\n".join(lines), encoding="utf-8")
        json.loads(US_BIRDS_PATH.read_text(encoding="utf-8"))  # must stay valid JSON
        count = sum(len(f["species"]) for f in families.values())
        self.stdout.write(f"Wrote {count} species in {len(families)} families to {US_BIRDS_PATH}")
