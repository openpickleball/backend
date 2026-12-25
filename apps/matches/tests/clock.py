"""Pin the date the Organizer change window reads (#566). Test setup only.

``permissions.organizer_change_refusal`` reads today in UTC from
``datetime.now(UTC)`` when no ``today`` is given. ``pin_today`` replaces
that clock for one test, so a window test does not depend on the live
clock crossing midnight between building the Event and the request.
"""

from datetime import UTC, date, datetime, time, tzinfo

import pytest

from apps.matches import permissions

# A fixed day before these tests were written (2026-12-10), so Event
# dates counted back from it are never in the future for the rest of the
# code, which reads the real clock.
PINNED_TODAY = date(2026, 11, 1)


def pin_today(monkeypatch: pytest.MonkeyPatch, day: date = PINNED_TODAY) -> date:
    """Make the change window read ``day`` as today (UTC). Returns it."""

    class PinnedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "PinnedDatetime":
            pinned = cls.combine(day, time(12), tzinfo=UTC)
            return pinned if tz is None else pinned.astimezone(tz)

    monkeypatch.setattr(permissions, "datetime", PinnedDatetime)
    return day
