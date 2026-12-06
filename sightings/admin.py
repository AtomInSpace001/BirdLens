from django.contrib import admin
from .models import Sighting, Observation


@admin.register(Sighting)
class SightingAdmin(admin.ModelAdmin):
    list_display = ("common_name", "scientific_name", "observation_date", "location_name", "count", "source")
    list_filter = ("source", "observation_date")
    search_fields = ("common_name", "scientific_name")


@admin.register(Observation)
class ObservationAdmin(admin.ModelAdmin):
    list_display = ("common_name", "scientific_name", "observed_on", "quality_grade", "source")
    list_filter = ("quality_grade", "source")
    search_fields = ("common_name", "scientific_name")
