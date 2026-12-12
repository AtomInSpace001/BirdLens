import json
import re
from functools import lru_cache
from pathlib import Path

WATERBIRD_KEYWORDS = frozenset({
    # Waterfowl
    "duck", "goose", "geese", "swan", "teal", "merganser", "bufflehead",
    "canvasback", "scaup", "redhead", "wigeon", "pintail", "shoveler",
    "scoter", "eider", "goldeneye", "mallard", "gadwall", "harlequin",
    "whistling-duck", "wood duck",
    # Loons & Grebes
    "loon", "grebe",
    # Pelicans & relatives
    "pelican", "cormorant", "anhinga", "booby", "frigatebird", "gannet",
    # Waders
    "heron", "egret", "bittern", "night-heron", "ibis", "spoonbill", "stork",
    # Rails & coots
    "rail", "coot", "gallinule", "moorhen", "crake",
    # Shorebirds
    "sandpiper", "snipe", "phalarope", "godwit", "curlew", "dowitcher",
    "turnstone", "dunlin", "yellowlegs", "willet", "knot", "sanderling",
    "ruff", "woodcock",
    # Gulls & terns
    "gull", "tern", "skimmer", "kittiwake", "skua", "jaeger",
    # Seabirds / alcids
    "murre", "puffin", "auk", "guillemot", "murrelet", "auklet",
    "dovekie", "razorbill",
    # Water-dependent raptors
    "osprey", "kingfisher",
})

RAPTOR_KEYWORDS = frozenset({
    "hawk", "eagle", "falcon", "kite", "harrier", "vulture", "condor",
    "owl", "kestrel", "merlin", "hobby", "caracara", "osprey",
})

SHOREBIRD_KEYWORDS = frozenset({
    "plover", "lapwing", "oystercatcher", "avocet", "stilt",
    "sandpiper", "godwit", "curlew", "turnstone", "dunlin", "snipe",
    "phalarope", "dowitcher", "yellowlegs", "willet", "knot",
    "sanderling", "ruff", "woodcock",
})

WARBLER_KEYWORDS = frozenset({
    "warbler", "redstart", "ovenbird", "waterthrush", "yellowthroat", "chat",
    "parula", "towhee",
})

HUMMINGBIRD_KEYWORDS = frozenset({"hummingbird", "hummer"})

SONGBIRD_KEYWORDS = frozenset({
    "sparrow", "finch", "bunting", "grosbeak", "oriole", "tanager", "cardinal",
    "robin", "thrush", "bluebird", "mockingbird", "catbird", "wren", "nuthatch",
    "chickadee", "titmouse", "blackbird", "grackle", "cowbird", "meadowlark",
    "junco", "flycatcher", "phoebe", "kingbird", "vireo", "swallow", "martin",
    "swift", "jay", "crow", "raven", "magpie", "nutcracker", "creeper",
    "kinglet", "gnatcatcher", "pipit", "lark", "starling", "waxwing",
    "thrasher", "longspur",
})

WATERBIRD_PENALTY = 0.05


# Species actively sought by bird photographers — vivid plumage, rarity, or charisma.
# iNat observation count is intentionally NOT used: common urban birds (pigeon,
# starling) pile up counts without being photogenic.
# Sources: osprey.com "America's Most Sought-After Birds", picturecorrect.com,
#          Macaulay Library target species, community photographer lists.
HIGHLY_PHOTOGENIC_KEYWORDS = frozenset({
    # Vivid / colorful passerines
    "bunting", "tanager", "painted bunting", "indigo bunting",
    "lazuli bunting", "varied bunting", "scarlet tanager",
    "western tanager", "summer tanager",
    # Hummingbirds (entire family)
    "hummingbird",
    # Warblers with striking plumage
    "blackburnian", "cerulean", "prothonotary", "kirtland",
    "golden-winged", "yellow warbler",
    # Orioles
    "oriole",
    # Raptors photographers seek
    "bald eagle", "golden eagle", "osprey", "peregrine falcon",
    "snowy owl", "great gray owl", "barred owl", "burrowing owl",
    "short-eared owl", "long-eared owl", "great horned owl",
    "northern pygmy-owl", "spotted owl",
    # Woodpeckers
    "pileated woodpecker", "red-headed woodpecker", "lewis's woodpecker",
    "white-headed woodpecker",
    # Exotic / striking waterbirds
    "roseate spoonbill", "whooping crane", "sandhill crane",
    "flamingo", "reddish egret", "wood stork",
    "wood duck", "harlequin duck",
    # Jays (colorful)
    "steller's jay", "blue jay", "green jay", "pinyon jay",
    "florida scrub-jay",
    # Trogons
    "trogon", "quetzal", "elegant trogon",
    # Seabirds / alcids
    "puffin", "tufted puffin", "atlantic puffin",
    "rhinoceros auklet", "marbled murrelet",
    # Kingfishers
    "belted kingfisher", "kingfisher",
    # Other charismatic species
    "roadrunner", "greater roadrunner",
    "vermilion flycatcher",
    "phainopepla",
    "varied thrush",
    "bohemian waxwing", "cedar waxwing",
    "lark bunting", "snow bunting",
    "rosy-finch",
    "crossbill",
    "evening grosbeak",
})


# ── Groups by family ─────────────────────────────────────────────────────────
# Groups come from each bird's family (birds/data/us_birds.json, built from
# eBird's taxonomy by `manage.py build_us_birds`). Matching names against
# keywords went wrong in ways nobody could list ahead of time: "owl" is in
# Yellowlegs and Meadowlark, "tern" in every Eastern and Western bird, "hawk"
# in Nighthawk. The keyword lists above are only a fallback for birds that
# aren't on the US list, such as escaped cage birds.

US_BIRDS_PATH = Path(__file__).resolve().parent / "data" / "us_birds.json"

FAMILY_GROUPS = {
    # Raptors
    "Accipitridae": "raptor", "Pandionidae": "raptor", "Falconidae": "raptor",
    "Cathartidae": "raptor", "Strigidae": "raptor", "Tytonidae": "raptor",
    "Trochilidae": "hummingbird",
    # Shorebirds
    "Scolopacidae": "shorebird", "Charadriidae": "shorebird", "Haematopodidae": "shorebird",
    "Recurvirostridae": "shorebird", "Jacanidae": "shorebird", "Burhinidae": "shorebird",
    "Glareolidae": "shorebird",
    # New World warblers (and Olive Warbler); Old World "warblers" are songbirds
    "Parulidae": "warbler", "Peucedramidae": "warbler",
    # Waterbirds: waterfowl, loons, grebes, waders, rails, seabirds
    "Anatidae": "waterbird", "Anseranatidae": "waterbird", "Gaviidae": "waterbird",
    "Podicipedidae": "waterbird", "Pelecanidae": "waterbird", "Phalacrocoracidae": "waterbird",
    "Anhingidae": "waterbird", "Sulidae": "waterbird", "Fregatidae": "waterbird",
    "Ardeidae": "waterbird", "Threskiornithidae": "waterbird", "Ciconiidae": "waterbird",
    "Rallidae": "waterbird", "Aramidae": "waterbird", "Gruidae": "waterbird",
    "Heliornithidae": "waterbird", "Laridae": "waterbird", "Stercorariidae": "waterbird",
    "Alcidae": "waterbird", "Procellariidae": "waterbird", "Hydrobatidae": "waterbird",
    "Oceanitidae": "waterbird", "Diomedeidae": "waterbird", "Phaethontidae": "waterbird",
    "Phoenicopteridae": "waterbird", "Alcedinidae": "waterbird",
}
SONGBIRD_ORDER = "Passeriformes"  # every other perching-bird family is a songbird

# Non-passerine families decided to be "other". A family in the data that is
# in neither list fails the tests, so new families get a deliberate choice.
OTHER_FAMILIES = frozenset({
    "Apodidae", "Bucerotidae", "Upupidae", "Caprimulgidae", "Casuariidae", "Columbidae",
    "Coraciidae", "Cuculidae", "Cracidae", "Numididae", "Odontophoridae", "Phasianidae",
    "Musophagidae", "Picidae", "Ramphastidae", "Pteroclidae", "Cacatuidae", "Psittacidae",
    "Psittaculidae", "Rheidae", "Struthionidae", "Tinamidae", "Trogonidae",
})

# Families whose birds need water nearby (the no-water penalty). Cranes and
# plovers feed in fields too, so they don't.
WATER_FAMILIES = (
    frozenset(f for f, g in FAMILY_GROUPS.items() if g == "waterbird") - {"Gruidae"}
) | {"Scolopacidae", "Haematopodidae", "Recurvirostridae", "Jacanidae", "Pandionidae"}
# Birds in those families that live away from water
DRY_LAND_SPECIES = frozenset({
    "Scolopax minor",        # American Woodcock
    "Bartramia longicauda",  # Upland Sandpiper
    "Dacelo novaeguineae",   # Laughing Kookaburra
})


@lru_cache(maxsize=1)
def us_families() -> dict[str, dict]:
    """Every US bird by family: {"Accipitridae": {"name": "Hawks, Eagles, and
    Kites", "order", "species": [[common name, scientific name], ...]}}."""
    return json.loads(US_BIRDS_PATH.read_text(encoding="utf-8"))["families"]


@lru_cache(maxsize=1)
def _families_by_name() -> tuple[dict, dict]:
    """({scientific name: family}, {lowercase common name: family})."""
    by_sci, by_common = {}, {}
    for family, info in us_families().items():
        for common, sci in info["species"]:
            by_sci[sci] = family
            by_common[common.lower()] = family
    return by_sci, by_common


def _family(common_name: str, scientific_name: str = "") -> str | None:
    by_sci, by_common = _families_by_name()
    return by_sci.get(scientific_name) or by_common.get(common_name.lower())


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z']+", text.lower())) + " "


def _names_any(common_name: str, keywords) -> bool:
    """Whole-word keyword match, for birds missing from the US list."""
    name = _words(common_name)
    return any(_words(kw) in name for kw in keywords)


def is_waterbird(common_name: str, scientific_name: str = "") -> bool:
    family = _family(common_name, scientific_name)
    if family is not None:
        return family in WATER_FAMILIES and scientific_name not in DRY_LAND_SPECIES
    return _names_any(common_name, WATERBIRD_KEYWORDS)


def get_species_category(common_name: str, scientific_name: str = "") -> str:
    """Returns one of: raptor, waterbird, warbler, hummingbird, shorebird, songbird, other."""
    family = _family(common_name, scientific_name)
    if family is not None:
        if family in FAMILY_GROUPS:
            return FAMILY_GROUPS[family]
        return "songbird" if us_families()[family]["order"] == SONGBIRD_ORDER else "other"
    for category, keywords in (
        ("raptor", RAPTOR_KEYWORDS), ("hummingbird", HUMMINGBIRD_KEYWORDS),
        ("shorebird", SHOREBIRD_KEYWORDS), ("warbler", WARBLER_KEYWORDS),
        ("waterbird", WATERBIRD_KEYWORDS), ("songbird", SONGBIRD_KEYWORDS),
    ):
        if _names_any(common_name, keywords):
            return category
    return "other"


def get_photo_appeal(common_name: str, inat_local_count: int, rarity_event: bool = False) -> str:
    """
    Returns "high", "medium", or "normal" photography appeal.
    "high" = keyword-matched photogenic species OR confirmed rare visitor
            (rare birds are inherently sought-after by photographers).
    "medium" = frequently observed locally (likely findable, worth a shot).
    Common urban birds (pigeon, starling) stay "normal" regardless of iNat count.
    """
    n = common_name.lower()
    if any(kw in n for kw in HIGHLY_PHOTOGENIC_KEYWORDS) or rarity_event:
        return "high"
    if inat_local_count >= 80:
        return "medium"
    return "normal"


def is_photogenic(common_name: str) -> bool:
    """On the list of birds photographers seek out (the Birds page's
    "Photogenic birds only", and a search's Photogenic tag without a rarity)."""
    return get_photo_appeal(common_name, 0) == "high"


def apply_habitat_filter(species_cards: list[dict], has_water: bool) -> list[dict]:
    """
    Penalize waterbirds when no water habitat is detected within the search radius.
    Marks each penalised card with habitat_filtered=True so the template can note it.
    Cards must be re-sorted by the caller after this call.
    """
    if has_water:
        return species_cards
    for card in species_cards:
        if is_waterbird(card["common_name"], card.get("scientific_name", "")):
            card["expected_score"] = round(card["expected_score"] * WATERBIRD_PENALTY, 6)
            card["habitat_filtered"] = True
    return species_cards
