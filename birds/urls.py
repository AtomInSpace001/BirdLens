from django.urls import path
from . import views

app_name = "birds"

urlpatterns = [
    path("", views.home, name="home"),
    path("results/", views.results_view, name="results"),
    path("results/birds/", views.birds_data_view, name="birds_data"),
    path("results/place/", views.place_profile_view, name="place_profile"),
    path("species/compare/<str:first>/", views.compare_find_view, name="compare_find"),
    path("species/compare/<str:first>/<str:second>/", views.compare_view, name="compare"),
    path("species/compare/<str:first>/<str:second>/sounds/", views.compare_sounds_view, name="compare_sounds"),
    path("species/<str:scientific_name>/", views.species_detail_view, name="species_detail"),
    path("species/<str:scientific_name>/ebird/", views.species_ebird_view, name="species_ebird"),
    path("species/<str:scientific_name>/guide/", views.species_guide_view, name="species_guide"),
    path("species/<str:scientific_name>/photo/", views.species_photo_view, name="species_photo"),
    path("species/<str:scientific_name>/photos/", views.species_photos_view, name="species_photos"),
    path("species/<str:scientific_name>/migration/", views.species_migration_view, name="species_migration"),
    path("species/<str:scientific_name>/migration/data/", views.species_migration_data_view,
         name="species_migration_data"),
    path("birds/", views.bird_index_view, name="bird_index"),
    path("migration/", views.migration_view, name="migration"),
    path("migration/moving/", views.migration_moving_view, name="migration_moving"),
    path("learn/", views.learn_index_view, name="learn"),
    path("learn/sounds/", views.ear_training_view, name="ear_training"),
    path("learn/sounds/birds/", views.ear_training_data_view, name="ear_training_data"),
    path("learn/sight/", views.sight_quiz_view, name="sight_quiz"),
    path("learn/sight/birds/", views.sight_quiz_data_view, name="sight_quiz_data"),
    path("learn/answer/", views.quiz_answer_view, name="quiz_answer"),
    path("sounds/<str:name>", views.sound_file_view, name="sound_file"),
    path("learn/news/headlines/", views.news_headlines_view, name="news_headlines"),
    path("learn/<slug:slug>/", views.learn_article_view, name="learn_article"),
    path("guide/", views.guide_view, name="guide"),
    path("guide/tours/", views.guide_tours_view, name="guide_tours"),
    path("map/", views.map_view, name="map"),
    path("map/hotspots/", views.hotspots_api_view, name="hotspots_api"),
    path("map/seasonal/", views.seasonal_obs_view, name="seasonal_api"),
]
