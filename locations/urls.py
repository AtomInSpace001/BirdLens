from django.urls import path
from .views import geocode_view

app_name = "locations"

urlpatterns = [
    path("geocode/", geocode_view, name='geocode'),
]