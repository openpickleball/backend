"""A player's stored rating before and after a calendar year or month.

The season recap (issue #737) and the month recap (issue #782) show both
official ratings (ADR 0103) as they were before the period and at its end.
Both are stored ``RatingHistory`` rows, which the schemas send as
shown ratings (ADR 0170): nothing is calculated here, and there is no
difference between the two (hard rule 2, ADR 0101). Two ratings from
different parameter sets are in different units, so they are never given
side by side (ADR 0178).

``RatingHistory.created_at`` is when OPEN stored a row, not when a match
was played, so a row is placed by its ``last_played``, the date of the
player's latest match the engine had counted. A row with none is ignored.

A rating that rests on a match that no longer counts is never shown: the
row must pass the ledger check (``_matches_ledger``), or the format is
left out. A replay stores a new row for the period only while the player
has no counted match in the format in a later one: after that every new
row belongs to the later period, and the format stays out of this one
unless the match counts again. This is more common for a month than for a
year, because a match of a later month usually follows soon.
One case is not left out: when no counted match in the format is left from
before the period, a stale row from then is no rating to start from, and
the player counts as first rated in the period.

A rating with fewer matches than count now is fine: a match recorded or
confirmed later is simply not in it. A match confirmed after one of a
later period was rated is never in this period's rating.

Accepted limit: the check compares numbers of matches, so a match that no
longer counts can be hidden by one that counts now and is not in the row.
That is a match recorded before the row and confirmed after it, a match
held during a replay that counts again before the next one, or a match that
counts but that the engine did not rate, such as a player's report that a
player on each team has not confirmed, or one over the engine's limit on
repeats. A replay's new row for the period takes the place of its newest one
only, so a rating shown as ``before``, or one of a past period, can stay
wrong for good.
"""

from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, TypedDict, cast

from apps.matches.models import OFFICIAL_RATING_FORMATS, Match, RatingFormat
from apps.ratings.models import RatingChangeKind, RatingHistory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


@dataclass(frozen=True, slots=True)
class YearRating:
    """The stored ratings around one year, or month, in one official format.

    ``after`` is the newest rating of the period. ``before`` is the newest
    one before it or, when the player was first rated in the period
    (``first_rated``), the period's first that rests only on matches that
    count. None then means that the first and the newest are the same row.
    ``before`` is also None when its rating is from another parameter set than
    ``after``'s. ``first_rated`` keeps its value, and no other row is used.
    """

    rating_format: RatingFormat
    before: RatingHistory | None
    after: RatingHistory
    first_rated: bool


class _Row(TypedDict):
    """The columns of a history row that decide whether it is shown."""

    id: int
    rating_format: str
    kind: str
    match_id: int | None
    matches_played: int
    last_played: date
    created_at: datetime


_ROW_FIELDS = tuple(_Row.__annotations__)


@dataclass(frozen=True, slots=True)
class _CountedMatch:
    """One of the player's matches that count now."""

    pk: int
    format: str
    played_on: date
    created_at: datetime


def _matches_ledger(row: _Row, counted: Sequence[_CountedMatch]) -> bool:
    """Whether every match in ``row``'s rating can still count.

    False for a live update whose own match does not count now, and for a
    row with more matches than the player has now in its format, played by
    its ``last_played`` and recorded before it. A match format's value is
    its official rating format's, so a doubles match of any kind is in
    ``doubles``.
    """
    if row["kind"] == RatingChangeKind.LIVE_UPDATE and not any(
        match.pk == row["match_id"] for match in counted
    ):
        return False
    possible = sum(
        match.format == row["rating_format"]
        and match.played_on <= row["last_played"]
        and match.created_at <= row["created_at"]
        for match in counted
    )
    return row["matches_played"] <= possible


def _chosen(
    earlier: _Row | None,
    in_period: Sequence[_Row],
    counted: Sequence[_CountedMatch],
    first_day: date,
) -> tuple[int | None, int, bool] | None:
    """The ids of the rows before and after, and whether first rated.

    ``in_period`` is oldest first and not empty, and ``first_day`` is
    the period's. None leaves the format out.
    """
    after = in_period[-1]
    # Never an older row instead: it is not the period's last rating.
    if after["kind"] == RatingChangeKind.REMOVED or not _matches_ledger(after, counted):
        return None
    if earlier is not None and earlier["kind"] != RatingChangeKind.REMOVED:
        if _matches_ledger(earlier, counted):
            return earlier["id"], after["id"], False
        if any(
            match.format == after["rating_format"] and match.played_on < first_day
            for match in counted
        ):
            # There was a rating before the period, but none stored is right.
            return None
    first = next(
        row
        for row in in_period
        if row["kind"] != RatingChangeKind.REMOVED and _matches_ledger(row, counted)
    )
    return (None if first is after else first["id"]), after["id"], True


def _ratings_around(
    account: "_User", first_day: date, last_day: date
) -> list[YearRating]:
    """``account``'s Player's stored ratings before and after the period from
    ``first_day`` to ``last_day``, both included.

    Singles then doubles, each only when it was rated in the period and the
    rows still match the matches that count. At most four queries, however
    many matches and rows. An Account with no Player has none.
    """
    rows = RatingHistory.objects.filter(
        player__account=account, rating_format__in=OFFICIAL_RATING_FORMATS
    )
    in_period: dict[str, list[_Row]] = {}
    for found in (
        rows.filter(last_played__range=(first_day, last_day))
        .order_by("created_at", "id")
        .values(*_ROW_FIELDS)
    ):
        row = cast(_Row, found)
        in_period.setdefault(row["rating_format"], []).append(row)
    if not in_period:
        return []
    earlier = {
        found["rating_format"]: cast(_Row, found)
        for found in rows.filter(last_played__lt=first_day)
        .order_by("rating_format", "-created_at", "-id")
        .distinct("rating_format")
        .values(*_ROW_FIELDS)
    }
    counted = [
        _CountedMatch(*values)
        for values in Match.objects.counted()
        .filter(participants__player__account=account, played_on__lte=last_day)
        .values_list("pk", "format", "played_on", "created_at")
    ]
    chosen = {
        rating_format: ids
        for rating_format in (RatingFormat.SINGLES, RatingFormat.DOUBLES)
        if rating_format in in_period
        and (
            ids := _chosen(
                earlier.get(rating_format), in_period[rating_format], counted, first_day
            )
        )
    }
    stored = RatingHistory.objects.in_bulk(
        {pk for before, after, _ in chosen.values() for pk in (before, after) if pk}
    )
    return [
        YearRating(
            rating_format=rating_format,
            before=_comparable(stored.get(before), stored[after]),
            after=stored[after],
            first_rated=first_rated,
        )
        for rating_format, (before, after, first_rated) in chosen.items()
    ]


def _comparable(
    before: RatingHistory | None, after: RatingHistory
) -> RatingHistory | None:
    """``before``, or None when its parameter set is not ``after``'s."""
    if before is None or before.params_version != after.params_version:
        return None
    return before


def year_ratings(account: "_User", year: int) -> list[YearRating]:
    """``account``'s Player's stored ratings before and after ``year``."""
    return _ratings_around(account, date(year, 1, 1), date(year, 12, 31))


def month_ratings(account: "_User", year: int, month: int) -> list[YearRating]:
    """``account``'s Player's stored ratings before and after one month."""
    _, days = monthrange(year, month)
    return _ratings_around(account, date(year, month, 1), date(year, month, days))
