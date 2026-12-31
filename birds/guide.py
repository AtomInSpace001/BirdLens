"""How to use LeBird: short tours of its real pages, and the guide page (/guide/).

Every word of both is here, so the two can't disagree. A tour is a few stops, each
lighting one part of a page and saying in a sentence or two what it's for.
static/js/tour.js shows them. "outing" goes from the home page to a search's results
and on to a bird's page; every other tour stays on one page. TASKS are the guide
page's parts, by what someone wants to do.

A stop is passed over while its part isn't on the page. birds/tests/test_guide.py opens
every page and fails when a part has gone for good, so a page that changes needs its
stops here to change with it.

Also a template built-in (see TEMPLATES in config/settings.py), for the header's ?.
"""
import hashlib
import json
from dataclasses import asdict, dataclass, replace
from functools import lru_cache

from django import template
from django.urls import reverse

register = template.Library()

# Somewhere with birds in every season, for a visitor with no place in mind
EXAMPLE = {"name": "Cape May, New Jersey", "short": "Cape May", "lat": 38.935, "lon": -74.906, "radius": 5}


@dataclass(frozen=True)
class Stop:
    page: str        # the page it's on, by its name in the urls
    at: str          # what it lights: the first of these showing (a CSS selector)
    title: str
    words: str
    also: str = ""   # and what it lights with it, while that shows
    after: str = ""  # something else to wait for, where the part is there before what it's about
    wait: int = 0    # seconds to give a part that comes after the page
    next: str = ""   # what its Next button says, when that does more than go on
    example: bool = False   # Next types EXAMPLE in the box it lights, while that's empty; only then is it called "next"


# ── The stops ────────────────────────────────────────────────────────────────

WHERE = Stop(
    "home", "#plan-form .search-row", "Where are you going?",
    "Type a city, a park or an address, and pick it from the list.", also="#suggestions",
)
HOW_FAR = Stop(
    "home", "#plan-form .plan-options", "How far, and when?",
    "Choose how many miles around it to look, and the day you'll go. Any day works, even months ahead.",
)
LIGHT = Stop(
    "results", "#light-day", "When to be there",
    "This is the day's light, from first to last. Amber is the golden hour: low, soft and best for photos. "
    "Under it are the best times to shoot.",
)
BIRDS = Stop(
    "results", "#species-grid > .tile", "The likeliest birds first",
    "Each bird has a score from 0 to 1. The higher it is, the likelier you are to find that bird on your day.", wait=20,
)
FILTERS = Stop(
    "results", "#category-filters", "Only the birds you want",
    "Show one kind of bird, such as raptors. Or choose Photogenic, for the birds photographers seek out and rare visitors.",
)
TRIP = Stop(
    "results", "#trip-actions > :first-child", "Keep it as a trip",
    "LeBird plans the day for you: which birds to look for, where to stand and when. The plan opens without a signal too. "
    "You'll need a free account.", also="#trip-actions .add-to-panel",
)
CHANCE = Stop(
    "species_detail", "#best", "Your best chance",
    "The weeks, the time of day and the hotspot where this bird is reported most, from 16 years of eBird checklists.",
)
PHOTOGRAPH = Stop(
    "species_detail", "#photographing", "How to photograph it",
    "The light that suits it, how to get close without scaring it off, and camera settings to start from.",
)

TOURS: dict[str, tuple[Stop, ...]] = {
    # One real outing, from a place to a bird. Next types the example place if they haven't typed theirs
    "outing": (
        replace(WHERE, example=True, next=f"Use {EXAMPLE['short']}",
                words=WHERE.words + f" No plans yet? Use ours: {EXAMPLE['name']}, famous for its migrating birds."),
        replace(HOW_FAR, next="Find birds"),
        LIGHT, BIRDS, FILTERS,
        replace(TRIP, next="Open a bird"),
        CHANCE, PHOTOGRAPH,
    ),
    # Just the button that keeps a trip, for the guide page
    "keep": (TRIP,),

    # The rest are each for the page they're named after: "Show me this page"
    "home": (
        WHERE, HOW_FAR,
        Stop("home", "#plan-form .plan-alt", "Already out there?",
             "LeBird can start from where you are. Your browser asks you first."),
    ),
    "results": (LIGHT, BIRDS, FILTERS, TRIP),
    "species_detail": (
        CHANCE,
        Stop("species_detail", "#listen", "Learn its voice",
             "Songs and calls to learn before you go. Most birds are heard before they're seen."),
        PHOTOGRAPH,
        Stop("species_detail", "#bird-lists", "Keep track of it",
             "Mark it once you've found or photographed it. If you want to see it, say so, and LeBird looks out for it "
             "when it plans your trips."),
    ),
    "map": (
        Stop("map", "#map-address", "Start with a place",
             "Look up a city, a park or an address to see the hotspots around it: the places birders go, from eBird.",
             also="#sugg-list", example=True, next=f"Use {EXAMPLE['short']}"),
        Stop("map", "#map", "Every circle is a hotspot",
             "The more species birders have recorded there, the bigger the circle. Press one to plan a shoot there.",
             after="#map-types", wait=20),
        Stop("map", "#map-types", "Only the places that suit you",
             "Pick a type, such as trails or marsh, and the map keeps the hotspots that fit. The species menu above works "
             "the same way.", wait=4),
        Stop("map", "#slider-section", "Slide through the year",
             "Each month shows the birds to expect here. It's a good way to choose when to go.", wait=4),
    ),
    "bird_index": (
        Stop("bird_index", "#bird-search .search-row", "Look up any bird",
             "Type its common or scientific name. Names it used to have work too."),
        Stop("bird_index", ".bird-groups", "Or browse by kind",
             "Show one group at a time. The number is how many birds are in it."),
        Stop("bird_index", ".bird-list > li", "Open one",
             "Its page says where and when you're likeliest to see it, what it sounds like and how to photograph it."),
    ),
    "migration": (
        Stop("migration", ".move-chart-wrap", "The year, week by week",
             "The taller the bar, the more birds are on the move that week. Press one to pick its week.",
             also=".move-peak", wait=8),
        # There's none in midwinter, or early in summer
        Stop("migration", "#move-list > li", "Who's on the move",
             "That week's birds, the most reported first. Open one to follow it on a map."),
        Stop("migration", "#map-find .search-row", "Or follow one bird",
             "Type its name to see where it's reported, week by week, and which way it goes in spring and fall."),
    ),
    "identify": (
        Stop("identify", "#pid-drop", "Start with a photo",
             "LeBird finds the bird in it and compares it with every bird on the US list. It doesn't keep your photo."),
        Stop("identify", "#pid-results", "What it could be",
             "The likeliest bird comes first. LeBird weighs how it looks against what's reported at that place and time of year."),
        Stop("identify", ".pid-context", "When and where",
             "Set the day and the place if your photo doesn't have them. Both make the answer better."),
        Stop("identify", ".pid-hero-more", "Got a whole folder?",
             "With Chrome or Edge on a computer, LeBird can sort your photos into a folder for each bird."),
    ),
    "sort": (
        Stop("sort", "#srt-unsupported", "This one needs a computer",
             "Chrome or Edge on a computer can open a folder for LeBird to sort. On a phone, Photo ID names the bird in one "
             "photo at a time."),
        Stop("sort", "#srt-app > section", "Choose a folder",
             "LeBird names the bird in each photo and shows you its answers to check. Nothing is copied or moved until "
             "you say so."),
        Stop("sort", "#srt-step-place", "Where were they taken?",
             "Only for photos that don't have a place of their own. It helps LeBird choose between birds that look alike."),
        Stop("sort", "#srt-step-identify", "Here, or on the server",
             "On this computer, your photos never leave it. The server is quicker if the computer is an older one."),
        Stop("sort", "#srt-review-h", "Check its answers",
             "Change any it got wrong. Then LeBird can put each photo in its bird's folder."),
    ),
    "trip": (
        Stop("trip", ".trip-bird", "The birds to go for",
             "The ones you want to see come first, then others with a good chance here. Mark each one as you find it, even "
             "without a signal.", wait=20),
        Stop("trip", ".trip-day", "Your day",
             "The light, the weather once it can be forecast, and where to be in the morning and evening.", wait=4),
        Stop("trip", ".trip-add", "Going on somewhere else?",
             "Add a shoot, for another place or another day. It gets birds, places and times of its own."),
        Stop("trip", "#trip-copy", "It opens without a signal",
             "This browser keeps a copy of your trip, for places with no service.", wait=1),
    ),
    "account": (
        Stop("account", ".account-counts", "Everything you've kept",
             "The birds you've found, photographed and want to see, and your trips. They're here on every device you sign in on."),
        Stop("account", "#found", "Your birds",
             "Mark a bird as found, on its page or its card, and it's kept here. It gets a check on every list too."),
        Stop("account", "#trips", "Your trips",
             "Each one opens its plan: the birds, the places and the light."),
    ),
    "learn": (
        Stop("learn", ".learn-quizzes-cards", "Know them before you go",
             "Pick a place, and LeBird quizzes you on the birds likely there, by sound or by sight. The ones you miss come "
             "back until you know them."),
        Stop("learn", ".guide-list > li", "Short guides",
             "Light, camera settings, getting close and more. Each takes a few minutes to read."),
    ),
}

# The end of the outing, by the ? it can be started from again
END = {
    "title": "Now plan your own",
    "words": "That's an outing with LeBird. To see it again, or for a short look at any page, press the ? up here.",
    "links": (("Plan a shoot", "birds:home"), ("Hotspot map", "birds:map"), ("Photo ID", "photo_id:identify"),
              ("Learn the birds", "birds:learn")),
}
NO_BIRDS = "The birds didn't load this time, so the tour stops here. Try the search again in a minute."


# ── The guide page ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Task:
    key: str                # its place on the page, and its drawing (templates/partials/guide_art.html)
    title: str
    short: str              # its name in the row of links
    steps: tuple[str, ...]  # HTML
    tour: str               # what Show me starts, on the page it begins on
    opens: tuple[tuple[str, str], ...] = ()   # other ways in: (words, the page's url name)


TASKS = (
    Task(
        "outing", "Plan an outing", "Plan an outing",
        ("Say where you're going, how far around it to look, and the day.",
         "See when the light is best. The weather joins it once the day is about a week away.",
         "Look through the birds, likeliest first. Show just one kind, or just the photogenic ones.",
         "Open a bird for its best weeks and time of day, its voice, and how to photograph it."),
        "outing",
    ),
    Task(
        "bird", "Find one particular bird", "Find a bird",
        ("Look it up by name. Scientific names and old names work too.",
         "Its page says where in the US it's likeliest, and when.",
         "Give it a place, such as your home town, to see its best weeks, time of day and hotspots near there.",
         "Press <b>Want to see</b>, and LeBird looks out for it when it plans your trips."),
        "bird_index",
    ),
    Task(
        "trip", "Keep a trip, and use it without a signal", "Keep a trip",
        ("On a search's results, press <b>Add to trip</b>. It needs a free account.",
         "LeBird plans it: the birds to go for, where to stand, and when the light is good.",
         "Open the trip on your phone before you leave. Your phone keeps a copy that opens without a signal.",
         "Mark birds as you find them, even without a signal. LeBird saves them once you're back in range."),
        "keep",
    ),
    Task(
        "map", "Explore the hotspot map", "Hotspot map",
        ("Look up a place to see the hotspots around it: the places birders go, from eBird.",
         "Show only the types that suit you, such as trails or marsh, or where one kind of bird is regular.",
         "Slide through the months to see what passes through, and when.",
         "Press a hotspot to plan a shoot there."),
        "map",
    ),
    Task(
        "photo", "Name the bird in a photo, or sort a folder of them", "Photo ID",
        ("Choose a photo. LeBird finds the bird in it and says what it's likeliest to be.",
         "Set the day and the place if the photo doesn't have them. Both make the answer better.",
         "Got a whole folder? With Chrome or Edge on a computer, LeBird sorts the photos into a folder for each bird, "
         "once you've checked its answers."),
        "identify", (("Sort a folder", "photo_id:sort"),),
    ),
    Task(
        "migration", "Follow migration", "Migration",
        ("Pick a week to see which birds are on the move across the lower 48 states.",
         "Narrow it to your part of the country, or to one kind of bird.",
         "Open a bird to watch where it's reported, week by week, and which way it goes in spring and fall."),
        "migration",
    ),
    Task(
        "learn", "Learn birds by sight and sound", "Learn the birds",
        ("Choose Sound ID or Sight ID, and a place: a park, a town or a whole state.",
         "LeBird asks you about the birds likely there. The ones you miss come back until you know them.",
         "Before a trip, use the quiz links on its page to learn just the birds you're going for."),
        "learn",
    ),
)

# The pages tours begin on, by their names in the urls
_ADDRESSES = {"home": "birds:home", "bird_index": "birds:bird_index", "map": "birds:map", "migration": "birds:migration",
              "learn": "birds:learn", "identify": "photo_id:identify"}


def tour_url(name: str, day) -> str:
    """The page a tour begins on, with ?tour= to start it there (static/js/help.js).
    day: the day of the example search, for the one that begins on its results."""
    if name == "keep":
        query = {"lat": EXAMPLE["lat"], "lon": EXAMPLE["lon"], "display_name": EXAMPLE["name"], "radius": EXAMPLE["radius"],
                 "target_date": day.isoformat(), "tour": name}
        return reverse("birds:results", query=query)
    return reverse(_ADDRESSES[TOURS[name][0].page], query={"tour": name})


# ── What tour.js reads ───────────────────────────────────────────────────────

@lru_cache
def tours_json() -> str:
    def said(stop):
        return {key: value for key, value in asdict(stop).items() if value}
    return json.dumps({
        "example": EXAMPLE,
        "home": reverse("birds:home"),
        "tours": {name: [said(stop) for stop in stops] for name, stops in TOURS.items()},
        "end": {**END, "links": [[words, reverse(url)] for words, url in END["links"]]},
        "no_birds": NO_BIRDS,
    }, separators=(",", ":"))


@register.simple_tag
def tours_url() -> str:
    """Where the tours are read from. Its address changes with them, so browsers can keep what they've read."""
    return reverse("birds:guide_tours", query={"v": hashlib.sha256(tours_json().encode()).hexdigest()[:10]})


@register.simple_tag(takes_context=True)
def page_tour(context) -> str:
    """The tour of the page being shown, for "Show me this page"; nothing for a page without one."""
    match = getattr(context.get("request"), "resolver_match", None)
    name = match.url_name if match else ""
    return name if name in TOURS and TOURS[name][0].page == name else ""
