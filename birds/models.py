from django.db import models


class Species(models.Model):
    common_name = models.CharField(max_length=200)
    scientific_name = models.CharField(max_length=200, unique=True)
    photo_url = models.URLField(blank=True, null=True)
    taxon_id = models.IntegerField(null=True, blank=True)
    ebird_species_code = models.CharField(max_length=20, blank=True, default="")
    baseline_score = models.FloatField(null=True, blank=True)
    recent_score = models.FloatField(null=True, blank=True)
    expected_score = models.FloatField(null=True, blank=True)
    confidence = models.CharField(
        max_length=10,
        choices=[("High", "High"), ("Medium", "Medium"), ("Low", "Low")],
        blank=True,
        default="",
    )
    last_seen_date = models.DateField(null=True, blank=True)

    def __str__(self):
        return self.common_name
