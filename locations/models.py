from django.conf import settings
from django.db import models


class GeocodeCache(models.Model):
    query_normalized = models.CharField(max_length=500, unique=True, db_index=True)
    lat = models.FloatField()
    lon = models.FloatField()
    display_name = models.TextField()
    raw_json = models.JSONField()
    provider = models.CharField(max_length=50, default="nominatim")
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.query_normalized


class SavedLocation(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="saved_locations",
    )
    name = models.CharField(max_length=200)
    lat = models.FloatField()
    lon = models.FloatField()
    display_name = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name
