"""URL configuration for BirdLens."""
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("birds.urls")),
    path("locations/", include("locations.urls")),
    path("photo-id/", include("photo_id.urls")),
    # The account page and its lists first, then allauth's sign-in pages
    path("accounts/", include("users.urls")),
    path("accounts/", include("allauth.urls")),
]
