"""URL configuration for BirdLens."""
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("birds.urls")),
    path("locations/", include("locations.urls")),
]
