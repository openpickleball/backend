"""The stored releases of the community charts (#722, ADR 0153).

``CommunityRelease`` holds what ``GET /api/v1/insights/community`` shows,
and what ``GET /api/v1/insights/predictions`` shows of OPEN's own matches, and
nothing more exact: a chart is stored only as ``apps.insights.disclosure``
published it (CS22). One row for each cadence, replaced in place by
``apps.insights.community.release_charts``, so no history of the counts is
kept.
"""

from typing import ClassVar

from django.db import models
from django.db.models import Q

from apps.ratings.models import VERSION_MAX_LENGTH


class ReleaseCadence(models.TextChoices):
    """How often a chart is released (CS21). The prediction charts have a rule
    of their own: at most weekly, and only after enough new matches (ADR
    0164)."""

    WEEKLY = "weekly", "Weekly"
    MONTHLY = "monthly", "Monthly"
    PREDICTIONS = "predictions", "Predictions"


class CommunityRelease(models.Model):
    """The last release of the charts of one cadence."""

    cadence = models.CharField(
        max_length=20, choices=ReleaseCadence.choices, unique=True
    )
    # The UTC date of the run. It decides which period the release is for.
    released_on = models.DateField()
    # disclosure.METHODS_VERSION when the charts were made.
    methods_version = models.CharField(max_length=VERSION_MAX_LENGTH)
    # Each published chart, as a viewer may see it, and the engine and
    # parameter versions behind it. Only a published prediction chart gives
    # its versions to a viewer (CS22, ADR 0164).
    charts = models.JSONField()
    # The names of the groups that were large enough, by chart, or by
    # "chart:format" for a chart of one format. It names hidden groups, so
    # it is only for the next release (CS12) and is never returned, cached,
    # or logged (CS22).
    large_enough = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(cadence__in=ReleaseCadence.values),
                name="insights_release_cadence",
            ),
        ]

    def __str__(self) -> str:
        return str(self.cadence)
