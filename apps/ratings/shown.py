"""The rating and the change OPEN sends for a stored one (#863, ADR 0170).

The database keeps the engine's real rating, which can be below 2.0 from
parameter set v2 on. No player, partner, or export ever gets one below 2.0,
so every place that sends a rating or a change gets it from here. The
function that keeps it at 2.0 or above is the engine's (hard rule 2), called
through ``apps.ratings.engine_adapter``.

- **Real to decide, shown to send.** Replays, live updates, predictions,
  ranks, percentiles, and the choice of a peak use the stored rating. Never
  store a shown rating on a rating row or give one to the engine.
- **The row's own parameter set decides,** never the setting or the newest
  replay: between a deploy and the recompute the stored ratings are still the
  old set's. A ``v1`` rating is sent as stored and its change is the engine's
  ``delta``. Any other set, one that is empty or not known included, goes
  through the engine's function.
- **A change is the shown rating after minus the shown one before,** each at
  two decimals, so it always agrees with the two ratings beside it. One that
  can't be tied to two real ratings is None, never the real ``delta``.
"""

from decimal import Decimal
from typing import Final

from django.db.models import Case, F, OuterRef, Q, QuerySet, Subquery, When
from django.db.models.functions import JSONObject

from apps.ratings import engine_adapter
from apps.ratings.display import two_decimals
from apps.ratings.models import RatingChangeKind, RatingHistory

# The one set whose ratings are sent as stored. It has none below 2.0.
_SENT_AS_STORED: Final = "v1"

# The annotation that ``with_rating_before()`` adds.
_PREVIOUS: Final = "previous_rating_row"


def shown_rating(rating: float, params_version: str | None) -> float:
    """The rating to send for the stored ``rating`` of set ``params_version``."""
    if params_version == _SENT_AS_STORED:
        return rating
    return engine_adapter.shown_rating(rating)


def shown_change(
    before: float | None,
    after: float,
    *,
    delta: float | None,
    params_version: str | None,
) -> float | None:
    """The change to send for a move from ``before`` to ``after``, both real.

    ``delta`` is the engine's own change, sent for ``v1`` only.
    """
    if params_version == _SENT_AS_STORED:
        return delta
    if before is None:
        return None
    # From the texts, as the card and the email show the two ratings.
    was, now = (
        Decimal(two_decimals(shown_rating(rating, params_version)))
        for rating in (before, after)
    )
    return float(now - was)


def with_rating_before(rows: QuerySet[RatingHistory]) -> QuerySet[RatingHistory]:
    """``rows`` with what ``shown_history_change()`` needs, in the same query.

    The rating before a row is that of the player's previous row in the
    format, by row id.
    """
    previous = (
        RatingHistory.objects.filter(
            player=OuterRef("player"),
            rating_format=OuterRef("rating_format"),
            pk__lt=OuterRef("pk"),
        )
        .order_by("-pk")
        .values(
            found=JSONObject(
                rating="rating", kind="kind", params_version="params_version"
            )
        )[:1]
    )
    return rows.annotate(**{_PREVIOUS: Subquery(previous)})


def shown_history_change(row: RatingHistory) -> float | None:
    """The change to send with ``row``, which ``with_rating_before()`` read.

    None for a replay or removed row, which has no change of its own.
    """
    # Read for every row, so that a query without it fails under any set.
    previous = getattr(row, _PREVIOUS)
    if row.kind != RatingChangeKind.LIVE_UPDATE or row.delta is None:
        return None
    before: float | None = None
    if previous is None or previous["kind"] == RatingChangeKind.REMOVED:
        # The first rating, or the first since a replay took it away. The
        # engine gives a rating 3 decimals and a change 5. Its starting rating
        # is not used: a doubles category can start from the doubles rating.
        before = round(row.rating - row.delta, 3)
    elif previous["params_version"] == row.params_version:
        before = float(previous["rating"])
    return shown_change(
        before, row.rating, delta=row.delta, params_version=row.params_version
    )


def update_params_version(update: str) -> Case:
    """The parameter set of a joined ``MatchUpdate``, named by ``update``.

    A replay's row has its replay's set. A live update's has none, so its set
    is read from the rating history rows written with it. Not a ``Coalesce``:
    a replay's own set can be empty.
    """
    live = RatingHistory.objects.filter(
        kind=RatingChangeKind.LIVE_UPDATE,
        match=OuterRef(f"{update}__match"),
        rating_format=OuterRef(f"{update}__rating_format"),
    ).values("params_version")[:1]
    return Case(
        When(
            Q(**{f"{update}__replay__isnull": False}),
            then=F(f"{update}__replay__params_version"),
        ),
        default=Subquery(live),
    )
