from django.contrib import admin
from .models import Species


@admin.register(Species)
class SpeciesAdmin(admin.ModelAdmin):
    list_display = ("common_name", "scientific_name", "expected_score", "confidence", "last_seen_date")
    search_fields = ("common_name", "scientific_name")
    list_filter = ("confidence",)
