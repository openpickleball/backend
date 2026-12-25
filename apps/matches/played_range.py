"""The dates a read of a player's matches may cover, both included.

Shared by the activity calendar (issue #726, ``apps.insights``) and the
performance against expectation (issue #55, ``apps.ratings.performance``),
so both take the same defaults and refuse the same ranges.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from apps.matches.services import latest_played_on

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
