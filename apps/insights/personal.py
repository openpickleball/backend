"""Personal insights: what a player may see about their own matches.

The activity calendar (issue #726) counts the matches that count toward
ratings (``Match.objects.counted()``) on each day the player played.
Every value is a plain count. Nothing here is rating math (hard rule 2).
The caller (``apps.insights.api``) passes the signed-in Account, so only
its own Player is ever read.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, TypedDict

from django.db.models import Count

from apps.matches.models import Match
from apps.matches.services import latest_played_on

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.contrib.auth.models import _User

# The longest range in one request, both ends included: any calendar year.
ACTIVITY_MAX_DAYS = 366
_LONGEST = timedelta(days=ACTIVITY_MAX_DAYS - 1)


@dataclass(frozen=True, slots=True)
class ActivityRange:
    """The dates an activity calendar covers, both included."""

    start: date
    end: date


class ActivityRangeRefused(Exception):
    """A range OPEN does not answer. ``message`` names no submitted value."""

    def __init__(self, field: str, code: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.code = code
        self.message = message


class DayCount(TypedDict):
    """One day played, and how many counted matches it has."""

    played_on: date
    matches_played: int


def activity_range(start: date | None, end: date | None) -> ActivityRange:
    """The range to answer for the dates asked, either of which may be None.

    The default end is the latest date OPEN accepts for a match now, so a
    match just recorded in a time zone ahead of UTC is in it. The default
    start makes the range as long as it may be. Raises
    ``ActivityRangeRefused`` for a range that is backwards or too long.
    """
    if end is None:
        end = latest_played_on()
    if start is None:
        # No date is earlier than date.min.
        start = end - min(_LONGEST, end - date.min)
    if end < start:
        raise ActivityRangeRefused(
            "end_date",
            "end_before_start",
            "The end date cannot be before the start date.",
        )
    if end - start > _LONGEST:
        raise ActivityRangeRefused(
            "start_date",
            "range_too_long",
            f"Ask for at most a year ({ACTIVITY_MAX_DAYS} days) at a time.",
        )
    return ActivityRange(start=start, end=end)


def matches_per_day(account: "_User", start: date, end: date) -> "Iterable[DayCount]":
    """The counted matches of ``account``'s Player on each day it played
    from ``start`` to ``end``, both included, oldest day first.

    A day with no counted match has no row, and an Account with no Player
    has none at all. The day is ``played_on`` as recorded, never a day
    worked out from ``played_at``. One query, however many matches. An
    Account has one Player, who is in a match once, so the join repeats no
    match.
    """
    return (
        Match.objects.counted()
        .filter(participants__player__account=account, played_on__range=(start, end))
        .values("played_on")
        .annotate(matches_played=Count("pk"))
        # Also replaces the model's ordering, which would split the groups.
        .order_by("played_on")
    )
