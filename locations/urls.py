from django.urls import path
from .views import geocode_view, suggest_view

app_name = "locations"

urlpatterns = [
    path("geocode/", geocode_view, name='geocode'),
    path("geocode/suggest/", suggest_view, name="suggest"),
]