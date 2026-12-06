from django.contrib import admin
from .models import SavedLocation, GeocodeCache


@admin.register(SavedLocation)
class SavedLocationAdmin(admin.ModelAdmin):
    list_display = ("name", "lat", "lon", "display_name", "created_at")


@admin.register(GeocodeCache)
class GeocodeCacheAdmin(admin.ModelAdmin):
    list_display = ("query_normalized", "display_name", "provider", "created_at", "last_used_at")
    search_fields = ("query_normalized", "display_name")
