"""The stored network snapshot (#580, ADR 0143).

``NetworkSnapshot`` holds what ``GET /api/v1/status/network`` publishes,
and nothing more exact: a count is stored only after
``apps.network.services.published_count`` rounded it. One row, replaced
in place by ``apps.network.services.refresh_network_snapshot``, so no
history of the counts is kept.
"""

from typing import ClassVar, Final

from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Mod
from django.db.models.lookups import Exact

from apps.ratings.models import FINGERPRINT_MAX_LENGTH, VERSION_MAX_LENGTH

# A count under the floor is never published, and every other count is
# rounded down to a multiple of the step (ADR 0143).
COUNT_FLOOR: Final = 10
COUNT_STEP: Final = 10

# The one row's primary key.
SNAPSHOT_PK: Final = 1

COUNT_FIELDS: Final = (
    "matches_total",
    "matches_last_30_days",
    "players_rated_singles",
    "players_rated_doubles",
    "organizers_active_last_30_days",
    "events_active_last_30_days",
    "partner_applications_approved",
)


def _published_count(field: str) -> models.CheckConstraint:
    """``field`` is null, or a count the rule publishes."""
    return models.CheckConstraint(
        condition=Q(**{f"{field}__isnull": True})
        | Q(Exact(Mod(F(field), COUNT_STEP), 0), **{f"{field}__gte": COUNT_FLOOR}),
        name=f"network_{field}_published",
    )


class NetworkSnapshot(models.Model):
    """The last published network stats. A null count is under the floor."""

    generated_at = models.DateTimeField()
    matches_total = models.PositiveIntegerField(null=True, blank=True)
    matches_last_30_days = models.PositiveIntegerField(null=True, blank=True)
    players_rated_singles = models.PositiveIntegerField(null=True, blank=True)
    players_rated_doubles = models.PositiveIntegerField(null=True, blank=True)
    organizers_active_last_30_days = models.PositiveIntegerField(null=True, blank=True)
    events_active_last_30_days = models.PositiveIntegerField(null=True, blank=True)
    partner_applications_approved = models.PositiveIntegerField(null=True, blank=True)
    # The last replay's provenance; null and empty when there is none.
    last_replay_as_of = models.DateField(null=True, blank=True)
    last_replay_config_version = models.CharField(
        max_length=VERSION_MAX_LENGTH, blank=True, default=""
    )
    last_replay_config_fingerprint = models.CharField(
        max_length=FINGERPRINT_MAX_LENGTH, blank=True, default=""
    )

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(id=SNAPSHOT_PK), name="network_snapshot_one_row"
            ),
            *(_published_count(field) for field in COUNT_FIELDS),
        ]

    def __str__(self) -> str:
        return "Network snapshot"
