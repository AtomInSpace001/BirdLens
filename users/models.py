"""BirdLens accounts and what they keep.

Signing in is optional: every page works without an account. An account keeps
a person's searched places, saved trips, and the birds they've found or want
to see, so these follow them between devices.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models, transaction
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils.http import urlencode

from core.dates import date_range


def results_url(place_name: str, lat: float, lon: float, radius: int | None = None, day=None) -> str:
    """The planner's results for a place, as the planner itself links to them."""
    params = {"lat": lat, "lon": lon, "display_name": place_name}
    if radius:
        params["radius"] = radius
    if day:
        params["target_date"] = day.isoformat()
    return reverse("birds:results") + "?" + urlencode(params)


class User(AbstractUser):
    """A BirdLens account. People sign in with their email address or with
    Google; the username is only for the admin site, and is filled in for
    them when they sign up."""

    # Set when someone clears their place history, so a device that still
    # has the old list can't send it back
    places_cleared_at = models.DateTimeField(null=True, blank=True)

    class Meta(AbstractUser.Meta):
        constraints = [
            # One account per email, whatever its capitals. Blank emails (an
            # admin made from the command line without one) don't count.
            models.UniqueConstraint(
                Lower("email"),
                condition=~models.Q(email=""),
                name="users_user_email_unique",
                violation_error_message="An account with this email address already exists.",
            ),
        ]


class PlaceSearch(models.Model):
    """A place this person searched for, kept with how often and how lately,
    like the browser's own list of past searches (birdlens_places)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="place_searches")
    name = models.CharField(max_length=300)
    lat = models.FloatField()
    lon = models.FloatField()
    # The planner's radius in miles and visit day, when the search came from it
    radius = models.PositiveSmallIntegerField(null=True, blank=True)
    date = models.DateField(null=True, blank=True)
    count = models.PositiveIntegerField(default=1)
    last_used = models.DateTimeField()

    class Meta:
        ordering = ["-last_used"]
        constraints = [
            models.UniqueConstraint(fields=["user", "name"], name="users_placesearch_one_per_name"),
        ]

    def __str__(self):
        return self.name

    @property
    def results_url(self) -> str:
        """Birds here today, as far around it as it was last searched."""
        return results_url(self.name, self.lat, self.lon, self.radius)


class _Days:
    """The days of a trip or a shoot: date, and end_date when there's more than one."""

    @property
    def last_day(self):
        return self.end_date or self.date

    @property
    def days(self) -> list:
        return [self.date + timedelta(days=n) for n in range((self.last_day - self.date).days + 1)]

    @property
    def when(self) -> str:
        """ "Saturday, December 19, 2026", or "December 19 to 21, 2026"."""
        words = date_range(self.date, self.last_day)
        return words if self.end_date else f"{self.date:%A}, {words}"

    @property
    def short_name(self) -> str:
        """The place's first two parts: "Cape May Point, Cape May County"."""
        return ",".join(self.place_name.split(",")[:2])


class TripManager(models.Manager):
    def plan(self, user, place_name, lat, lon, radius, date, end_date=None) -> "Trip":
        """A new trip, with this place and these days as its first shoot."""
        with transaction.atomic():
            trip = self.create(user=user, place_name=place_name, date=date, end_date=end_date)
            Shoot.objects.create(trip=trip, place_name=place_name, lat=lat, lon=lon, radius=radius,
                                 date=date, end_date=end_date)
        return trip


class Trip(_Days, models.Model):
    """A trip: one or more shoots, each a place and its days. The trip runs from
    its first shoot's first day to its last shoot's last day, and is named for
    its first place. The plan itself isn't stored; opening the trip works it out
    again (birds.trip_plan), shoot by shoot."""

    MAX_DAYS = 14   # a trip is one time of year: each shoot's birds are looked up for its middle day

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="trips")
    place_name = models.CharField(max_length=300)   # its first shoot's
    date = models.DateField()                       # its first day
    end_date = models.DateField(null=True, blank=True)   # its last day, when there's more than one
    created_at = models.DateTimeField(auto_now_add=True)

    # The private link a calendar app can follow the trip by, once it's asked for
    calendar_token = models.CharField(max_length=43, unique=True, null=True, blank=True, editable=False)

    objects = TripManager()

    class Meta:
        ordering = ["date", "created_at"]

    def __str__(self):
        return f"{self.place_name}, {self.date}"

    @property
    def url(self) -> str:
        return reverse("users:trip", args=[self.pk])

    def refresh_span(self) -> None:
        """Set its days and name from its shoots, after one is added, changed or removed."""
        shoots = list(self.shoots.all())
        if not shoots:
            return
        first, last = shoots[0].date, max(s.last_day for s in shoots)
        self.date, self.end_date, self.place_name = first, last if last > first else None, shoots[0].place_name
        self.save(update_fields=["date", "end_date", "place_name"])

    def span_with(self, first, last, leaving_out=None) -> int:
        """How many days the trip would run with a shoot on these days (and
        without the shoot leaving_out, one whose days are changing)."""
        days = [(s.date, s.last_day) for s in self.shoots.all() if s.pk != getattr(leaving_out, "pk", None)]
        days.append((first, last))
        return (max(d[1] for d in days) - min(d[0] for d in days)).days + 1


class Shoot(_Days, models.Model):
    """One place on a trip, how far around it, and its day or days, and whether
    it's for their mornings, their evenings or both."""

    # In this order, a morning at one place comes before the same day's evening at another
    BOTH, MORNINGS, EVENINGS = "all", "am", "pm"
    OUTINGS = {BOTH: "Mornings and evenings", MORNINGS: "Mornings only", EVENINGS: "Evenings only"}
    PARTS = {BOTH: ("morning", "evening"), MORNINGS: ("morning",), EVENINGS: ("evening",)}

    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="shoots")
    place_name = models.CharField(max_length=300)
    lat = models.FloatField()
    lon = models.FloatField()
    radius = models.PositiveSmallIntegerField()
    date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    outings = models.CharField(max_length=3, choices=OUTINGS, default=BOTH)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "outings", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["trip", "lat", "lon", "radius", "date"], name="users_shoot_one_per_search"),
        ]

    def __str__(self):
        return f"{self.place_name}, {self.date}"

    @property
    def parts(self) -> tuple[str, ...]:
        return self.PARTS[self.outings]

    @property
    def when_exactly(self) -> str:
        """When it is, and which outings if not both: "December 19 to 21, 2026, mornings only"."""
        if self.outings == self.BOTH:
            return self.when
        return f"{self.when}, {self.parts[0]}{'s' if self.end_date else ''} only"

    @property
    def results_url(self) -> str:
        return results_url(self.place_name, self.lat, self.lon, self.radius, self.date)

    @property
    def directions_url(self) -> str:
        return f"https://www.google.com/maps/dir/?api=1&destination={self.lat},{self.lon}"


class TripPhoto(models.Model):
    """One photo in a trip's recap: the bird in it, its day and its shoot.
    Never the photo itself, its name or (unless asked) its place. The code is
    made in the browser from the photo's name, size and date (SHA-256), so a
    photo added twice counts once."""

    MAX_PER_TRIP = 5000

    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="photos")
    code = models.CharField(max_length=64)
    scientific_name = models.CharField(max_length=120)
    common_name = models.CharField(max_length=120)
    day = models.DateField(null=True, blank=True)        # empty when the photo doesn't say
    # The shoot it was taken at: empty for elsewhere on the trip, and when the shoot is removed
    shoot = models.ForeignKey(Shoot, on_delete=models.SET_NULL, null=True, blank=True, related_name="photos")
    # Where, to about 100 m: only when the person asks, and never for the birds eBird hides
    lat = models.FloatField(null=True, blank=True)
    lon = models.FloatField(null=True, blank=True)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["day", "added_at"]
        constraints = [
            models.UniqueConstraint(fields=["trip", "code"], name="users_tripphoto_one_per_code"),
        ]

    def __str__(self):
        return f"{self.common_name}, {self.day}"


class UserBird(models.Model):
    """A bird on someone's lists: found (with the day they found it),
    photographed (the day they got a photo of it they're happy with, which
    means found by then too), and/or saved to see later. A row with none of
    them is deleted."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="birds")
    scientific_name = models.CharField(max_length=120)
    common_name = models.CharField(max_length=120)
    found_on = models.DateField(null=True, blank=True)
    photographed_on = models.DateField(null=True, blank=True)
    saved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["common_name"]
        constraints = [
            models.UniqueConstraint(fields=["user", "scientific_name"], name="users_userbird_one_per_bird"),
        ]

    def __str__(self):
        return self.common_name

    @property
    def found(self) -> bool:
        return self.found_on is not None

    @property
    def photographed(self) -> bool:
        return self.photographed_on is not None
