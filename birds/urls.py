from django.urls import path
from . import views

app_name = "birds"

urlpatterns = [
    path("", views.home, name="home"),
    path("results/", views.results_view, name="results"),
    path("results/birds/", views.birds_data_view, name="birds_data"),
    path("results/place/", views.place_profile_view, name="place_profile"),
    path("species/<str:scientific_name>/", views.species_detail_view, name="species_detail"),
    path("species/<str:scientific_name>/guide/", views.species_guide_view, name="species_guide"),
    path("map/", views.map_view, name="map"),
    path("map/hotspots/", views.hotspots_api_view, name="hotspots_api"),
    path("map/seasonal/", views.seasonal_obs_view, name="seasonal_api"),
]
