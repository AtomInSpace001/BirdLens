"""What kind of place an eBird hotspot is, from its name.

eBird gives a hotspot a name, a place and its counts, but no type. Its name
usually says: "Everglades NP--Anhinga Trail" is a park and a trail, and
"Bear River MBR--Auto Tour Loop" a refuge with a wildlife drive. A name can
name several types, or none: a road on its own ("Egypt Road") gets none.

Words count whole, so "Parkway" isn't a park and "Airfield" isn't a field.
A name can mislead, as a "Point" on a lake reads as coast: the map says the
types come from names.
"""
import re

# (key, the map's chip, the word for one) in the order the map shows them,
# and the words in a name that make a hotspot that type
_RULES = [
    ("trail", "Trails", "trail",
     r"trails?|trailheads?|boardwalks?|greenways?|paths?|walkways?|riverwalk|nature walk"),
    ("park", "Parks", "park",
     r"parks?|pk|metro ?parks?|sp|np|sra|state recreation area|recreation area|preserve|reserve|reservation"
     r"|natural area|nature (center|area|preserve|park)|arboretum|gardens?|sanctuary|ecological area"
     r"|environmental area"),
    ("refuge", "Refuges", "refuge",
     r"nwr|refuge|mbr|wma|swa|fwa|wildlife (management )?area|wildlife management unit|fish and wildlife area"
     r"|game lands?|state game area|conservation area|wildlife preserve"),
    ("water", "Lakes & rivers", "lake or river",
     r"lakes?|ponds?|reservoirs?|lagoons?|impoundments?|rivers?|creeks?|brooks?|streams?|canals?|dam|spillway"
     r"|wtp|wwtp|wastewater|water treatment|treatment (plant|ponds?)|sewage (ponds?|lagoons?)|settling ponds?"),
    ("marsh", "Marshes", "marsh",
     r"marsh(es)?|salt ?marsh|wetlands?|sloughs?|swamps?|bogs?|fens?|bayous?|estuary|mud ?flats?|tidal flats?"),
    ("coast", "Coast", "coast",
     r"beach(es)?|coast(al)?|shore(line)?|seashore|bay|harbou?r|inlet|jett(y|ies)|piers?|point|pt|islands?|isl"
     r"|cove|ocean|seawall|marina|lighthouse|dunes?|cape|spit|breakwater"),
    ("woods", "Woods", "woods",
     r"forests?|woods|woodlands?|grove|woodlot|nf|state forest"),
    ("fields", "Fields", "fields",
     r"fields?|farms?|prairies?|grasslands?|pastures?|ranch|meadows?|barrens|savanna|sod farms?"),
    ("drive", "Wildlife drives", "wildlife drive",
     r"auto[- ]?tour( route| loop| road)?|wildlife drive|scenic drive|driving (tour|loop)|tour (loop|route|road)"
     r"|auto route"),
]

# Whole words: not inside another word, and not "Parks'" or "St. Mark's" halves
TYPES = [(key, label, word, re.compile(rf"(?<![\w'])(?:{words})(?![\w'])", re.IGNORECASE))
         for key, label, word, words in _RULES]


def types_of(name: str) -> list[str]:
    """The keys of the types a hotspot's name says it is, in TYPES order."""
    return [key for key, _, _, rule in TYPES if rule.search(name or "")]


def type_choices() -> list[dict]:
    """The types as the map offers them: [{"key", "label", "word"}]."""
    return [{"key": key, "label": label, "word": word} for key, label, word, _ in TYPES]
