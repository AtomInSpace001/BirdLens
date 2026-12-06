from django.db import models


class Sighting(models.Model):
    """One eBird observation record."""
    common_name = models.CharField(max_length=200)
    scientific_name = models.CharField(max_length=200, db_index=True)
    observation_date = models.DateField()
    latitude = models.FloatField()
    longitude = models.FloatField()
    location_name = models.CharField(max_length=500, blank=True, default="")
    count = models.IntegerField(null=True, blank=True)
    source = models.CharField(max_length=20, default="ebird")
    fetched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["scientific_name", "observation_date"]),
        ]

    def __str__(self):
        return f"{self.common_name} on {self.observation_date}"


class Observation(models.Model):
    """One iNaturalist research-grade observation record."""
    taxon_id = models.IntegerField(db_index=True)
    scientific_name = models.CharField(max_length=200, db_index=True)
    common_name = models.CharField(max_length=200, blank=True, default="")
    photo_url = models.URLField(blank=True, null=True)
    observed_on = models.DateField()
    latitude = models.FloatField()
    longitude = models.FloatField()
    quality_grade = models.CharField(max_length=20, default="research")
    source = models.CharField(max_length=20, default="inaturalist")
    fetched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["scientific_name", "observed_on"]),
        ]

    def __str__(self):
        return f"{self.common_name} on {self.observed_on}"
