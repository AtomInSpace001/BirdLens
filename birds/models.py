"""What the quizzes learn from everyone's answers (birds/quiz_scores.py): totals
for each question, and nothing about who answered."""
from django.db import models

SOUNDS, SIGHT = "sounds", "sight"
KINDS = {SOUNDS: "Sound ID", SIGHT: "Sight ID"}


class QuizClue(models.Model):
    """One photo or recording: how often it was asked about, and named right."""

    kind = models.CharField(max_length=6, choices=KINDS)
    scientific_name = models.CharField(max_length=120)
    page = models.CharField(max_length=200)   # its own page, on iNaturalist or xeno-canto
    asked = models.PositiveIntegerField(default=0)
    right = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "scientific_name", "page"], name="birds_quizclue_one_per_page"),
        ]

    def __str__(self):
        return f"{self.scientific_name}, {self.page}"


class QuizMixUp(models.Model):
    """One bird taken for another: how often the other was among the answers to a
    question about it, and how often it was the one picked."""

    kind = models.CharField(max_length=6, choices=KINDS)
    scientific_name = models.CharField(max_length=120)
    other = models.CharField(max_length=120)
    offered = models.PositiveIntegerField(default=0)
    picked = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "quiz mix-up"
        constraints = [
            models.UniqueConstraint(fields=["kind", "scientific_name", "other"], name="birds_quizmixup_one_per_pair"),
        ]

    def __str__(self):
        return f"{self.scientific_name} taken for {self.other}"
