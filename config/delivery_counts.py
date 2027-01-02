"""What became of the emails and pushes that OPEN sent (#811, ADR 0165).

The send tasks tell this module how each run ended: the message was sent, OPEN
will try again, or OPEN gave up. A push can also find that its subscription has
expired. Each is a total of OPEN (OD4). Never an address, a subject, a body, a
push endpoint, a row id, or a template (OD3). Nothing here is counted for one
recipient, and opens and clicks are never measured.

Two kinds of keys in Valkey, written through ``config.counters``:

- **The counts of each 5 minutes,** which all staff see by the hour: how the
  runs ended, and the range that the time from queued to sent falls in.
- **The emails of each UTC day by group,** which need ``accounts.view_user``
  (OD32). The number of account emails follows the sign-ups, so the key of the 5
  minutes never holds a group. The key of a day expires at a time that the day
  alone decides. A time to live that starts again at each write would show when
  the last email went.

**Counting comes last.** A task counts after the database says what became of the
message, so nothing that goes wrong here can send one again. No function that
writes raises anything, and each drops a soft time limit that comes while it
counts, because its caller has only short work left.
"""

import contextlib
import logging
import time
from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Final

from celery.exceptions import SoftTimeLimitExceeded

from config import counters, response_times
from config.counters import Command
from config.task_counters import WAIT_BOUNDS

logger = logging.getLogger(__name__)


# The values are stored, so a renamed one starts again.
class EmailEnd(StrEnum):
    """How one run of the send task ended."""

    SENT = "sent"
    # OPEN tries again, by a retry or by the sweep.
    RETRIED = "retried"
    # OPEN gave up.
    FAILED = "failed"


class PushEnd(StrEnum):
    """How one run of the push task ended."""

    SENT = "sent"
    RETRIED = "retried"
    FAILED = "failed"
    # The push service no longer knows the subscription, and OPEN deleted it.
    EXPIRED = "expired"


class EmailGroup(StrEnum):
    """What an email is about. ``apps.emails.groups`` decides."""

    ACCOUNT = "account"
    MATCH = "match"
    ORGANIZER = "organizer"
    OTHER = "other"


TICKS: Final = "ticks"
DAY_SECONDS: Final = 24 * 60 * 60
# How long the counts of a day stay after it ended.
DAY_KEPT_SECONDS: Final = 3 * DAY_SECONDS

_time = time.time


# Writing


def count_email(
    end: EmailEnd,
    group: EmailGroup,
    *,
    waited: float | None = None,
    number: int = 1,
) -> None:
    """Count ``number`` emails. ``waited`` is how many seconds a sent one took
    from queued to sent."""

    def commands(now: float) -> list[Command]:
        window = counters.window_key("delivery", now)
        found: list[Command] = [("HINCRBY", window, f"email:{end}", number)]
        if waited is not None and end is EmailEnd.SENT:
            label = response_times.label_for(waited, WAIT_BOUNDS)
            found.append(("HINCRBY", window, f"email_wait:{label}", number))
        return [
            *found,
            ("EXPIRE", window, counters.KEEP_SECONDS),
            *_on_day(now, f"{group}:{end}", number),
        ]

    _count(commands)


def count_push(end: PushEnd) -> None:
    def commands(now: float) -> list[Command]:
        window = counters.window_key("delivery", now)
        return [
            ("HINCRBY", window, f"push:{end}", 1),
            ("EXPIRE", window, counters.KEEP_SECONDS),
        ]

    _count(commands)


def mark() -> None:
    """Say that emails and pushes are being counted, so an hour or a day without
    one is zero and not a gap (OD23). The email sweep does, every 15 minutes."""

    def commands(now: float) -> list[Command]:
        window = counters.window_key("delivery", now)
        return [
            ("HINCRBY", window, TICKS, 1),
            ("EXPIRE", window, counters.KEEP_SECONDS),
            *_on_day(now, TICKS, 1),
        ]

    _count(commands)


def _count(commands: Callable[[float], list[Command]]) -> None:
    with contextlib.suppress(SoftTimeLimitExceeded):
        try:
            counters.write(commands(_time()))
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # Counting must never change the work.
            logger.warning("A delivery was not counted: %s", type(exc).__name__)


def _day_key(at: float) -> str:
    return f"open-counters:email-groups:{_day(at)}"


def _day(at: float) -> int:
    return int(at // DAY_SECONDS * DAY_SECONDS)


def _expires(at: float) -> int:
    return _day(at) + DAY_SECONDS + DAY_KEPT_SECONDS


def _on_day(now: float, field: str, number: int) -> list[Command]:
    key = _day_key(now)
    return [
        ("HINCRBY", key, field, number),
        # Not when this write was: see the top of this module.
        ("EXPIREAT", key, _expires(now)),
    ]


# Reading. Both raise when Valkey fails.


def read_counts(starts: Iterable[float]) -> tuple[list[dict[str, int]], bool]:
    """What each 5 minutes from ``starts`` counted, and whether anything was
    being counted in them.

    Only the keys of this module tell that, with a count or a mark of the sweep.
    The worker marks a key of its own, but it did so before it counted emails, so
    the hours before that release would read as zero.
    """
    found = counters.read(
        [("HGETALL", counters.window_key("delivery", at)) for at in starts]
    )
    return [_numbers(window) for window in found], any(found)


def read_day(start: float) -> dict[str, int]:
    """What the UTC day from ``start`` counted, as ``<group>:<end>``. Empty when
    nothing was counting, and for a day that Valkey no longer holds, without
    asking it: the sampler wants every kept day that has no row."""
    if _expires(start) <= _time():
        return {}
    [found] = counters.read([("HGETALL", _day_key(start))])
    return _numbers(found)


def _numbers(stored: dict[str, str]) -> dict[str, int]:
    return {name: int(count) for name, count in stored.items()}
