from django.urls import path

from . import views

app_name = "photo_id"

urlpatterns = [
    path("", views.identify_page, name="identify"),
    path("find/", views.find_view, name="find"),
    path("identify/", views.identify_view, name="identify_photo"),
    path("rank/", views.rank_view, name="rank"),
    path("sort/", views.sort_page, name="sort"),
    path("model/<str:name>", views.model_file_view, name="model_file"),
]
