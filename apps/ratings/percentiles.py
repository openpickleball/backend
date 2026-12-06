"""Rating percentiles (issue #57, ADR 0109).

A percentile is a stat, not a rating: the share of the other players in
a format's population whose stored rating is strictly lower, a whole
number from 0 to 100. Equal ratings get the same value, the best gets
100, and the lowest 0. Only the two official ratings, singles and
doubles (ADR 0103), have one; a category format never does. Stored
ratings are only counted and compared exactly, never computed, adjusted,
or rounded (hard rule 2), and the share is integer math, so it has no
rounding error.

The population is ``percentile_population()``: the ranking candidates
(``ranking_candidates()``, the one eligibility function, which reads the
ranking setting and no age, so a player aged 13 to 17 is never in it)
whose rating is not provisional. It has no area. A format with fewer than
``PERCENTILE_MINIMUM_POPULATION`` players stores no percentile.

``refresh_percentiles()`` (the beat task, every 15 minutes) stores the
values in ``RatingPercentile`` and deletes the rows of players who left
a population. It writes only what changed and clears the lookup's
``PERCENTILES_SCOPE`` after commit only when something did. The lookup
shows a stored value only while the player is in the population now
(``with_shown_percentile()``), so a player who leaves loses it at once,
while other players' values move at the next refresh.

No response holds a position, a rank, or a population count
(ADR 0074 decision 1). Logs hold counts only, never a player.
"""

import hashlib
import logging
from dataclasses import dataclass
from typing import Final

from django.db import connection, transaction
from django.db.models import (
    Case,
    Exists,
    F,
    OuterRef,
    PositiveSmallIntegerField,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.expressions import Window
from django.db.models.functions import Rank
from django.utils import timezone

from apps.matches.models import OfficialRatingFormat
from apps.ratings.cache import PERCENTILES_SCOPE, invalidate_on_commit
from apps.ratings.models import RatingPercentile, RatingState
from apps.ratings.rankings import ranking_candidates

logger = logging.getLogger(__name__)

# The smallest population that stores percentiles, the same size as the
# area ranking minimum, so a value never describes a handful of players.
PERCENTILE_MINIMUM_POPULATION: Final = 5
# The lookup annotation's name on a RatingState.
SHOWN_PERCENTILE: Final = "shown_percentile"
# A fixed Postgres advisory lock key (signed 64 bits) that serializes
# refreshes. Taken from a digest so it shares no value with the match
# locks, whose keys are digests of other payloads.
_LOCK_KEY: Final = int.from_bytes(
    hashlib.sha256(b"open:ratings:percentile-refresh").digest()[:8],
    "big",
    signed=True,
)


@dataclass(frozen=True)
class PercentileRefresh:
    """One refresh's counts: values stored after it, written, and deleted."""

    stored: int
    changed: int
    removed: int


def percentile_population(
    rating_format: OfficialRatingFormat | str,
) -> QuerySet[RatingState]:
    """The ratings a percentile in ``rating_format`` counts.

    The ranking candidates (``ranking_candidates``), whose rating is not
    provisional: replayed, with no live update since (the SQL form of
    ``RatingState.provisional``). A category format raises ``ValueError``.
    """
    return ranking_candidates(rating_format).filter(
        calculated_as_of__isnull=False, live_updates_since_recalculation=0
    )


def _computed(rating_format: OfficialRatingFormat) -> dict[int, int]:
    """Each population player's percentile in ``rating_format``, by row id.

    ``RANK()`` over the rating, lowest first, minus one, is how many
    ratings are strictly lower. Reads only the player id and the rank, so
    no encrypted field is loaded. Empty under the minimum population.
    """
    rows = list(
        percentile_population(rating_format)
        .annotate(rank=Window(Rank(), order_by=F("rating").asc()))
        .values_list("player_id", "rank")
    )
    size = len(rows)
    if size < PERCENTILE_MINIMUM_POPULATION:
        return {}
    return {player_id: ((rank - 1) * 100) // (size - 1) for player_id, rank in rows}


def _lock() -> None:
    """Hold the refresh lock until the transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LOCK_KEY])


def refresh_percentiles() -> PercentileRefresh:
    """Store every population player's percentile; delete the others.

    In one transaction, under a transaction advisory lock, so two
    refreshes never interleave. Writes only the values that changed (an
    upsert) and deletes the rows of players no longer in a population, or
    in a format under the minimum. When it wrote or deleted anything, it
    clears ``PERCENTILES_SCOPE`` after commit. Logs counts only.
    """
    with transaction.atomic():
        _lock()
        wanted: dict[tuple[int, str], int] = {}
        for rating_format in OfficialRatingFormat:
            for player_id, value in _computed(rating_format).items():
                wanted[(player_id, rating_format.value)] = value
        stored = {
            (player_id, rating_format): (pk, value)
            for pk, player_id, rating_format, value in (
                RatingPercentile.objects.values_list(
                    "pk", "player_id", "rating_format", "percentile"
                )
            )
        }
        now = timezone.now()
        changed = [
            RatingPercentile(
                player_id=player_id,
                rating_format=rating_format,
                percentile=value,
                refreshed_at=now,
            )
            for (player_id, rating_format), value in sorted(wanted.items())
            if (player_id, rating_format) not in stored
            or stored[(player_id, rating_format)][1] != value
        ]
        removed = sorted(pk for key, (pk, _) in stored.items() if key not in wanted)
        if changed:
            RatingPercentile.objects.bulk_create(
                changed,
                update_conflicts=True,
                unique_fields=["player", "rating_format"],
                update_fields=["percentile", "refreshed_at"],
            )
        if removed:
            RatingPercentile.objects.filter(pk__in=removed).delete()
        if changed or removed:
            invalidate_on_commit(PERCENTILES_SCOPE)
    outcome = PercentileRefresh(
        stored=len(wanted), changed=len(changed), removed=len(removed)
    )
    logger.info(
        "Rating percentiles refreshed: %s stored, %s changed, %s removed.",
        outcome.stored,
        outcome.changed,
        outcome.removed,
    )
    return outcome


def with_shown_percentile(states: QuerySet[RatingState]) -> QuerySet[RatingState]:
    """``states``, each with the percentile the lookup shows for it.

    Annotated as ``shown_percentile``: the stored value, only for an
    official format and only while that state is in the format's
    population now (checked live in the same query, through
    ``percentile_population``), else None. So a player who leaves the
    population (leaves rankings, turns provisional, loses established)
    gets None at once, before the next refresh deletes the row.
    """
    stored = RatingPercentile.objects.filter(
        player=OuterRef("player"), rating_format=OuterRef("rating_format")
    ).values("percentile")[:1]
    return states.annotate(
        **{
            SHOWN_PERCENTILE: Case(
                *(
                    When(
                        Q(rating_format=rating_format)
                        & Exists(
                            percentile_population(rating_format).filter(
                                pk=OuterRef("pk")
                            )
                        ),
                        then=Subquery(stored),
                    )
                    for rating_format in OfficialRatingFormat
                ),
                default=Value(None),
                output_field=PositiveSmallIntegerField(null=True),
            )
        }
    )
