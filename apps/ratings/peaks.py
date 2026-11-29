"""A player's peak ratings (issue #174).

Per rating format the player has a current rating in, two peaks, each the
replay history row that set it:

- the window peak: the highest rating of a replay whose ``as_of`` is on or
  after ``window_start`` (``today`` less ``window_days``), with no upper
  bound, since a replay's ``as_of`` can be a day past today
  (``replay_as_of()``). None when no replay row falls in the window: it
  never falls back to the current rating.
- the lifetime high: the highest rating of any replay.

Only authoritative replay rows (``kind=replay``) count, never a live
update or a removed row (hard rule 3). Only rows on the current rating's
parameter set count (its ``parameter_fingerprint``): a recompute under a
new engine config gives values that are not comparable with the old
ones. And only rows written after the latest ``removed`` row for that
player and format (by ``created_at``, then id; replays serialize on the
snapshot lock), so a rating a replay removed and a later replay rated
again does not bring back its old peaks. Values are compared as stored, a
plain maximum with no formula and no rounding (hard rule 2). A tie goes
to the earliest replay, the date the value was first reached, then the
row's ``created_at`` and id, so the answer is always the same. A replay
row's ``calculated_as_of`` equals its replay's ``as_of`` (``apply_rating()``
enforces it), so the window filters on the row.

Two queries, whatever the history's length, through the partial index
``ratings_history_peak_idx``. Read-only: nothing here writes.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.ratings.models import RatingChangeKind, RatingHistory, RatingState


@dataclass(frozen=True)
class FormatPeaks:
    """The replay rows that set a rating format's two peaks."""

    window_peak: RatingHistory | None
    lifetime_high: RatingHistory


@dataclass(frozen=True)
class PeakRatings:
    """A player's peaks, keyed by rating format, and the window used."""

    window_days: int
    window_start: date
    formats: dict[RatingFormat, FormatPeaks]


def _highest(rows: QuerySet[RatingHistory]) -> dict[RatingFormat, RatingHistory]:
    """The highest row per rating format; ties to the earliest replay."""
    found = (
        rows.select_related("replay")
        .order_by("rating_format", "-rating", "calculated_as_of", "created_at", "id")
        .distinct("rating_format")
    )
    return {RatingFormat(row.rating_format): row for row in found}


def peak_ratings(
    player: Player, *, window_days: int, today: date | None = None
) -> PeakRatings:
    """``player``'s window peak and lifetime high in each rating format.

    ``today`` defaults to today's UTC date, as ``replay_as_of()`` uses.
    Only formats with a current ``RatingState`` appear, so no peak shows
    for a rating a replay removed, and only rows on that state's parameter
    set and after the format's latest removal count.
    """
    if today is None:
        today = timezone.now().date()
    window_start = today - timedelta(days=window_days)
    later_removal = RatingHistory.objects.filter(
        player=player,
        kind=RatingChangeKind.REMOVED,
        rating_format=OuterRef("rating_format"),
    ).filter(
        Q(created_at__gt=OuterRef("created_at"))
        | Q(created_at=OuterRef("created_at"), id__gt=OuterRef("id"))
    )
    replays = (
        RatingHistory.objects.filter(player=player, kind=RatingChangeKind.REPLAY)
        .filter(
            Exists(
                RatingState.objects.filter(
                    player=player,
                    rating_format=OuterRef("rating_format"),
                    parameter_fingerprint=OuterRef("parameter_fingerprint"),
                )
            )
        )
        .exclude(Exists(later_removal))
    )
    lifetime = _highest(replays)
    window = _highest(replays.filter(calculated_as_of__gte=window_start))
    return PeakRatings(
        window_days=window_days,
        window_start=window_start,
        formats={
            rating_format: FormatPeaks(
                window_peak=window.get(rating_format), lifetime_high=high
            )
            for rating_format, high in sorted(
                lifetime.items(), key=lambda item: item[0]
            )
        },
    )
