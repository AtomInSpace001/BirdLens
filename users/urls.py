from django.urls import path

from . import views

app_name = "users"

# Mounted at accounts/, beside allauth's sign-in pages (accounts/login/ and so on)
urlpatterns = [
    path("", views.account_view, name="account"),
    path("birds/", views.my_birds_view, name="my_birds"),
    # Before the one-bird path, which would otherwise take "found" for a bird's name
    path("birds/found/", views.birds_found_view, name="birds_found"),
    path("birds/<str:scientific_name>/", views.bird_update_view, name="bird_update"),
    path("trips/", views.trip_save_view, name="trip_save"),
    # Here, not in static/: a service worker only looks after pages below its own address
    path("trips/worker.js", views.trip_worker_view, name="trip_worker"),
    path("trips/<int:trip_id>/", views.trip_view, name="trip"),
    path("trips/<int:trip_id>/plan/", views.trip_plan_view, name="trip_plan"),
    path("trips/<int:trip_id>/calendar.ics", views.trip_calendar_view, name="trip_calendar"),
    path("trips/<int:trip_id>/calendar/", views.trip_calendar_link_view, name="trip_calendar_link"),
    path("trips/<int:trip_id>/photos/", views.trip_photos_view, name="trip_photos"),
    path("trips/<int:trip_id>/photos/remove/", views.trip_photos_remove_view, name="trip_photos_remove"),
    path("trips/<int:trip_id>/shoots/", views.shoot_add_view, name="shoot_add"),
    path("trips/<int:trip_id>/shoots/<int:shoot_id>/days/", views.shoot_days_view, name="shoot_days"),
    path("trips/<int:trip_id>/shoots/<int:shoot_id>/delete/", views.shoot_delete_view, name="shoot_delete"),
    path("trips/<int:trip_id>/delete/", views.trip_delete_view, name="trip_delete"),
    path("places/", views.places_view, name="places"),
    path("places/clear/", views.places_clear_view, name="places_clear"),
    path("delete/", views.delete_account_view, name="delete_account"),
]
