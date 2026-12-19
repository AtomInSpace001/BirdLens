from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import PlaceSearch, Shoot, Trip, User, UserBird


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    list_display = ("email", "username", "date_joined", "last_login", "is_staff")
    search_fields = ("email", "username", "first_name", "last_name")
    ordering = ("-date_joined",)


@admin.register(UserBird)
class UserBirdAdmin(admin.ModelAdmin):
    list_display = ("common_name", "user", "found_on", "saved")
    list_filter = ("saved",)
    search_fields = ("common_name", "scientific_name", "user__email")
    raw_id_fields = ("user",)


class ShootInline(admin.TabularInline):
    model = Shoot
    extra = 0


@admin.register(Trip)
class TripAdmin(admin.ModelAdmin):
    list_display = ("place_name", "user", "date", "end_date")
    inlines = [ShootInline]
    search_fields = ("place_name", "user__email")
    raw_id_fields = ("user",)


@admin.register(PlaceSearch)
class PlaceSearchAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "count", "last_used")
    search_fields = ("name", "user__email")
    raw_id_fields = ("user",)
