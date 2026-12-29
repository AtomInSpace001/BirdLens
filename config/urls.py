"""URL configuration for BirdLens."""
from allauth.account.decorators import secure_admin_login
from django.contrib import admin
from django.urls import include, path

from core import pages
from users.views import calendar_feed_view

# The admin site signs in with email on the ordinary page, where guessing a
# password is limited. Its own form would take any number of tries.
admin.site.login = secure_admin_login(admin.site.login)

urlpatterns = [
    path("admin/", admin.site.urls),
    path("robots.txt", pages.robots_view, name="robots"),
    path("privacy/", pages.privacy_view, name="privacy"),
    path("terms/", pages.terms_view, name="terms"),
    path("credits/", pages.credits_view, name="credits"),
    path("", include("birds.urls")),
    path("locations/", include("locations.urls")),
    path("photo-id/", include("photo_id.urls")),
    # The account page and its lists first, then allauth's sign-in pages
    path("accounts/", include("users.urls")),
    path("calendar/<str:token>.ics", calendar_feed_view, name="trip_calendar_feed"),
    path("accounts/", include("allauth.urls")),
]
