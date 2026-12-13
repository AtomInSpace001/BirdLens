"""Build locations/data/us_places.tsv: the US towns, counties and states LeBird
suggests as someone types a place.

The free place search LeBird uses for addresses (OpenStreetMap's Nominatim)
bans apps that send it every keystroke, so suggestions come from this list.
All of it is in the public domain, from the Census Bureau and the US
Geological Survey. Run this about once a year, with the four files downloaded
to a folder:

  - 2025_Gaz_place_national.zip, 2025_Gaz_counties_national.zip and
    2025_Gaz_cousubs_national.zip, from
    https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/
  - sub-est2025.csv, from
    https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/cities/totals/
  - DomesticNames_National_Text.zip, from
    https://www.usgs.gov/us-board-on-geographic-names/download-gnis-data

    python scripts/build_us_places.py path/to/folder

Each line: kind (city, county or state), name, state, latitude, longitude, size
(to list bigger places first), and a county where a state has two places by
one name. A town sits at its centre in the USGS's list where that has it: the
middle of its land, from the Census, can be far from the streets (San
Francisco's is in the ocean, thanks to its islands).
"""
import csv
import io
import math
import re
import sys
import unicodedata
import zipfile
from collections import defaultdict
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "locations" / "data" / "us_places.tsv"
SKIP_STATES = {"PR"}    # the searches LeBird answers are for the states and DC
# Where towns and townships, not cities, are how people name a place
TOWN_STATES = {"CT", "MA", "ME", "NH", "RI", "VT", "NY", "NJ"}
KIND = re.compile(
    r"\s+(CDP|city|town|township|village|borough|municipality|plantation|corporation|"
    r"city and borough|urban county|(metropolitan|metro|unified|consolidated) government)$")
# The Census's legal names, as people say them
SAID = {
    ("ID", "Boise City"): "Boise", ("HI", "Urban Honolulu"): "Honolulu",
    ("TN", "Nashville-Davidson"): "Nashville", ("KY", "Louisville/Jefferson County"): "Louisville",
    ("KY", "Lexington-Fayette"): "Lexington", ("GA", "Athens-Clarke County"): "Athens",
    ("GA", "Augusta-Richmond County"): "Augusta", ("GA", "Macon-Bibb County"): "Macon",
    ("CT", "Hartford"): "Hartford",
}
PEOPLE_PER_SQ_MILE = 800   # a rough size for the places without a population estimate


def rows(folder: Path, archive: str, encoding: str = "utf-8-sig"):
    with zipfile.ZipFile(folder / archive) as z:
        name = next(n for n in z.namelist() if n.endswith(".txt"))
        with io.TextIOWrapper(z.open(name), encoding) as f:
            for row in csv.DictReader(f, delimiter="|"):
                yield {k.strip(): (v or "").strip() for k, v in row.items() if k}


def fold(name: str) -> str:
    text = unicodedata.normalize("NFD", name.lower())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c))))


def miles(a, b) -> float:
    dy = (a[0] - b[0]) * 69.1
    dx = (a[1] - b[1]) * 69.1 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


def plain_name(state: str, legal: str) -> str:
    name = KIND.sub("", legal.replace(" (balance)", "").strip())
    return SAID.get((state, name), name)


def main(folder: Path) -> None:
    people = {}
    with open(folder / "sub-est2025.csv", encoding="latin-1", newline="") as f:
        for r in csv.DictReader(f):
            n = int(r["POPESTIMATE2025"])
            key = {"162": r["STATE"] + r["PLACE"], "172": r["STATE"] + r["PLACE"],
                   "061": r["STATE"] + r["COUNTY"] + r["COUSUB"], "050": r["STATE"] + r["COUNTY"],
                   "040": r["STATE"]}.get(r["SUMLEV"])
            if key:
                people[key] = max(people.get(key, 0), n)

    centres, settled = defaultdict(list), defaultdict(list)   # by state and name, and by state
    for r in rows(folder, "DomesticNames_National_Text.zip"):
        if r["feature_class"] == "Populated Place" and float(r["prim_lat_dec"] or 0):
            place = (float(r["prim_lat_dec"]), float(r["prim_long_dec"])), r["county_name"]
            centres[r["state_numeric"], fold(r["feature_name"])].append(place)
            settled[r["state_numeric"]].append(place)

    def centre(state_number, name, middle):
        """The town's own centre and county: the nearest place by that name,
        or the state's only one if that's not too far; else the middle of its land."""
        found = sorted((miles(middle, at), at, county) for at, county in centres.get((state_number, fold(name)), []))
        if found and (found[0][0] <= 20 or len(found) == 1 and found[0][0] <= 60):
            return found[0][1], found[0][2]
        return middle, ""

    towns = []
    def add_town(r, size):
        state, name = r["USPS"], plain_name(r["USPS"], r["NAME"])
        middle = float(r["INTPTLAT"]), float(r["INTPTLONG"])
        at, county = centre(r["GEOID"][:2], name, middle)
        towns.append({"name": name, "state": state, "number": r["GEOID"][:2], "at": at, "county": county,
                      "size": size or round(float(r["ALAND_SQMI"]) * PEOPLE_PER_SQ_MILE)})

    for r in rows(folder, "2025_Gaz_place_national.zip"):
        if r["USPS"] not in SKIP_STATES:
            add_town(r, people.get(r["GEOID"]))
    by_name = defaultdict(list)
    for t in towns:
        by_name[t["state"], fold(t["name"])].append(t)
    for r in rows(folder, "2025_Gaz_cousubs_national.zip"):
        size = people.get(r["GEOID"])
        if r["USPS"] not in TOWN_STATES or not size or not KIND.search(r["NAME"]):
            continue
        here = float(r["INTPTLAT"]), float(r["INTPTLONG"])
        same = [t for t in by_name[r["USPS"], fold(plain_name(r["USPS"], r["NAME"]))] if miles(t["at"], here) < 10]
        if same:   # a village or CDP at the heart of a town by the same name
            same[0]["size"] = max(same[0]["size"], size)
        else:
            add_town(r, size)

    lines, land = [], defaultdict(list)
    for r in rows(folder, "2025_Gaz_counties_national.zip"):
        if r["USPS"] in SKIP_STATES:
            continue
        at, area = (float(r["INTPTLAT"]), float(r["INTPTLONG"])), float(r["ALAND"])
        land[r["USPS"], r["GEOID"][:2]].append((at, area))
        lines.append(("county", r["NAME"], r["USPS"], at, people.get(r["GEOID"], 0), ""))
    for (state, number), counties in land.items():
        total = sum(area for _, area in counties)
        middle = tuple(sum(at[i] * area for at, area in counties) / total for i in (0, 1))
        if state != "DC":   # a city, and in the list as one
            lines.append(("state", "", state, middle, people[number], ""))

    by_name = defaultdict(list)
    for t in sorted(towns, key=lambda t: -t["size"]):
        # A city and the metro government it merged into are one place
        twins = by_name[t["state"], fold(t["name"])]
        if not any(miles(t["at"], other["at"]) < 10 for other in twins):
            twins.append(t)
    for t in (t for twins in by_name.values() for t in twins):
        county = ""
        if len(by_name[t["state"], fold(t["name"])]) > 1:
            county = t["county"] or min((miles(t["at"], at), where) for at, where in settled[t["number"]])[1]
        lines.append(("city", t["name"], t["state"], t["at"], t["size"], county))

    # One line each, the biggest first within a kind, so next year's changes read well in a diff
    order = {"state": 0, "county": 1, "city": 2}
    lines.sort(key=lambda x: (order[x[0]], x[2], fold(x[1]), -x[4]))
    OUT.parent.mkdir(exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write("# US states, counties and towns, for place suggestions. Built by scripts/build_us_places.py from\n"
                "# the Census Bureau's 2025 Gazetteer and population estimates and the USGS's place names (GNIS),\n"
                "# all in the public domain. kind, name, state, latitude, longitude, size, county\n")
        for kind, name, state, (lat, lon), size, county in lines:
            f.write("\t".join((kind, name, state, f"{lat:.4f}", f"{lon:.4f}", str(size), county)).rstrip("\t") + "\n")
    print(f"{len(lines):,} places to {OUT}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
