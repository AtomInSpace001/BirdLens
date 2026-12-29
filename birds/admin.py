"""The quizzes' totals, to see which questions are hard. Nothing here is edited by
hand; deleting a row starts its count again."""
from django.contrib import admin
from django.db.models import ExpressionWrapper, F, FloatField
from django.utils.html import format_html

from birds.directory import by_scientific_name
from birds.quiz_scores import JUDGED, UNCLEAR

from .models import QuizClue, QuizMixUp


def _name(scientific_name: str) -> str:
    bird = by_scientific_name().get(scientific_name)
    return bird.common_name if bird else scientific_name


def _share(part: str, whole: str):
    return ExpressionWrapper(F(part) * 1.0 / F(whole), output_field=FloatField())


class Totals(admin.ModelAdmin):
    """list_filter and ordering come from each; a row can be deleted, not added or changed."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class EnoughAnswers(admin.SimpleListFilter):
    title, parameter_name = "answers", "answers"

    def lookups(self, request, model_admin):
        return [("enough", f"{JUDGED} or more"), ("unclear", "Left out of the quizzes")]

    def queryset(self, request, queryset):
        if self.value() == "enough":
            return queryset.filter(asked__gte=JUDGED)
        if self.value() == "unclear":
            return queryset.filter(asked__gte=JUDGED, share__lte=UNCLEAR)
        return queryset


@admin.register(QuizClue)
class QuizClueAdmin(Totals):
    list_display = ("bird", "kind", "named_right", "asked", "its_page")
    list_filter = ("kind", EnoughAnswers)
    search_fields = ("scientific_name",)
    ordering = ("-asked",)

    def get_queryset(self, request):
        return super().get_queryset(request).filter(asked__gt=0).annotate(share=_share("right", "asked"))

    @admin.display(ordering="scientific_name")
    def bird(self, clue):
        return _name(clue.scientific_name)

    @admin.display(ordering="share")
    def named_right(self, clue):
        return f"{clue.share:.0%}"

    @admin.display(description="photo or recording")
    def its_page(self, clue):
        return format_html('<a href="{0}" target="_blank" rel="noopener noreferrer">{0}</a>', clue.page)


@admin.register(QuizMixUp)
class QuizMixUpAdmin(Totals):
    list_display = ("bird", "taken_for", "kind", "how_often", "offered")
    list_filter = ("kind",)
    search_fields = ("scientific_name", "other")
    ordering = ("-picked",)

    def get_queryset(self, request):
        return super().get_queryset(request).filter(offered__gt=0).annotate(share=_share("picked", "offered"))

    @admin.display(ordering="scientific_name")
    def bird(self, mix_up):
        return _name(mix_up.scientific_name)

    @admin.display(ordering="other")
    def taken_for(self, mix_up):
        return _name(mix_up.other)

    @admin.display(ordering="share")
    def how_often(self, mix_up):
        return f"{mix_up.share:.0%}"
