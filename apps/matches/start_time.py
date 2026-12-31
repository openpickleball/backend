"""Reads the start time a submission gives for a match (#941, ADR 0179).

The partner format's ``played_at`` and the CSV column ``playedAt`` both use
``parse_start_time``, so they take the same text and refuse it with the same
codes. The time is local to the place, with that place's UTC offset, because
the match's date and the order of play depend on both.

Nothing here converts a time to UTC: near the years 1 and 9999 that has no
answer. Every message is fixed text and never repeats the value.
"""

import re
from datetime import date, datetime, timedelta
from typing import Final

from apps.matches.models import MAX_UTC_OFFSET_MINUTES, MIN_UTC_OFFSET_MINUTES

START_TIME_MESSAGE: Final = (
    "Enter the start time as YYYY-MM-DDTHH:MM and the UTC offset, such as "
    "2026-06-01T18:30-05:00."
)
UTC_OFFSET_MESSAGE: Final = (
    "Give the UTC offset where the match was played, such as -05:00, not Z."
)
START_DATE_MESSAGE: Final = "The start time must be on the date played, in local time."

# ASCII digits only. The hour stops at 23, because Python reads 24:00 as the
# next day from 3.14 on.
_START_TIME: Final = re.compile(
    r"(?P<local>[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,9})?)?)"
    r"(?P<offset>[Zz]|[+-][0-9]{2}:[0-5][0-9])?"
)
# These give the instant, not the offset of the place.
_NO_PLACE: Final = frozenset({None, "Z", "z", "-00:00"})


class StartTimeError(ValueError):
    """A start time that is refused. ``message`` is fixed text."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse_start_time(value: object) -> datetime:
    """The aware time ``value`` gives, at the offset written in it.

    Raises ``StartTimeError`` with ``invalid_played_at`` for a value that is
    not text in the documented form, a date or time that does not exist, or
    an offset no place uses, and with ``utc_offset_required`` for a good
    time that does not say the place's offset. Digits of a second past six
    are dropped.
    """
    invalid = StartTimeError("invalid_played_at", START_TIME_MESSAGE)
    match = _START_TIME.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise invalid
    try:
        datetime.fromisoformat(match["local"])
    except ValueError:
        raise invalid from None
    if match["offset"] in _NO_PLACE:
        raise StartTimeError("utc_offset_required", UTC_OFFSET_MESSAGE)
    try:
        started = datetime.fromisoformat(match[0])
    except ValueError:
        # An offset of a day or more.
        raise invalid from None
    if not MIN_UTC_OFFSET_MINUTES <= offset_minutes(started) <= MAX_UTC_OFFSET_MINUTES:
        raise invalid
    return started


def offset_minutes(started: datetime) -> int:
    """The offset of a time from ``parse_start_time``, in minutes east of
    UTC, as ``Match.played_at_utc_offset`` stores it."""
    offset = started.utcoffset()
    if offset is None:
        raise ValueError("A start time has its UTC offset.")
    return offset // timedelta(minutes=1)


def check_start_date(started: datetime, played_on: date) -> None:
    """Raise ``StartTimeError`` (``played_at_not_on_played_on``) unless the
    date written in the time is ``played_on``."""
    if started.date() != played_on:
        raise StartTimeError("played_at_not_on_played_on", START_DATE_MESSAGE)
