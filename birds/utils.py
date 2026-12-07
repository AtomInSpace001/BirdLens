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


def is_waterbird(common_name: str) -> bool:
    name_lower = common_name.lower()
    return any(kw in name_lower for kw in WATERBIRD_KEYWORDS)


def get_species_category(common_name: str) -> str:
    """Returns one of: raptor, waterbird, warbler, hummingbird, shorebird, songbird, other."""
    n = common_name.lower()
    if any(kw in n for kw in RAPTOR_KEYWORDS):
        return "raptor"
    if any(kw in n for kw in HUMMINGBIRD_KEYWORDS):
        return "hummingbird"
    if any(kw in n for kw in SHOREBIRD_KEYWORDS):
        return "shorebird"
    if any(kw in n for kw in WARBLER_KEYWORDS):
        return "warbler"
    if any(kw in n for kw in WATERBIRD_KEYWORDS):
        return "waterbird"
    if any(kw in n for kw in SONGBIRD_KEYWORDS):
        return "songbird"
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


def apply_habitat_filter(species_cards: list[dict], has_water: bool) -> list[dict]:
    """
    Penalize waterbirds when no water habitat is detected within the search radius.
    Marks each penalised card with habitat_filtered=True so the template can note it.
    Cards must be re-sorted by the caller after this call.
    """
    if has_water:
        return species_cards
    for card in species_cards:
        if is_waterbird(card["common_name"]):
            card["expected_score"] = round(card["expected_score"] * WATERBIRD_PENALTY, 6)
            card["habitat_filtered"] = True
    return species_cards
