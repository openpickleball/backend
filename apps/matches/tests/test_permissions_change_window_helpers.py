"""The window rule ``organizer_change_refusal`` shares with the CSV upload
(#585).

``window_closed_after`` is the change window (#566): closed when today,
in UTC, is more than ``ORGANIZER_CHANGE_WINDOW_DAYS`` days after the
Event's end date; ``change_window_closed`` applies it to the stored end
date read by id. The own-player helper went with #596: a member may
change a match they played in, except a disputed one. Made-up data only.
"""

from datetime import date, timedelta
from typing import Any

import pytest

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.permissions import (
    ORGANIZER_CHANGE_WINDOW_DAYS,
    change_window_closed,
    window_closed_after,
)
from apps.matches.tests.clock import pin_today

pytestmark = pytest.mark.django_db

END_DATE = date(2026, 6, 30)
LAST_OPEN_DAY = END_DATE + timedelta(days=ORGANIZER_CHANGE_WINDOW_DAYS)


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(
        organizer=verified_organizer(),
        start_date=date(2026, 5, 1),
        end_date=END_DATE,
    )
    return made


def test_the_window_is_open_until_the_thirtieth_day(event: Event) -> None:
    assert not change_window_closed(event.pk, today=END_DATE)
    assert not change_window_closed(event.pk, today=LAST_OPEN_DAY)


def test_the_window_is_closed_from_the_thirty_first_day(event: Event) -> None:
    assert change_window_closed(event.pk, today=LAST_OPEN_DAY + timedelta(days=1))


def test_the_window_reads_the_stored_end_date(event: Event) -> None:
    event.end_date = LAST_OPEN_DAY + timedelta(days=5)  # not saved

    assert change_window_closed(event.pk, today=LAST_OPEN_DAY + timedelta(days=1))


def test_the_window_defaults_to_today_in_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    today = pin_today(monkeypatch)
    open_event: Event = EventFactory.create(
        organizer=verified_organizer(),
        start_date=today - timedelta(days=60),
        end_date=today - timedelta(days=ORGANIZER_CHANGE_WINDOW_DAYS),
    )
    closed_event: Event = EventFactory.create(
        organizer=verified_organizer(),
        start_date=today - timedelta(days=60),
        end_date=today - timedelta(days=ORGANIZER_CHANGE_WINDOW_DAYS + 1),
    )

    assert not change_window_closed(open_event.pk)
    assert change_window_closed(closed_event.pk)


def test_a_missing_event_is_closed(event: Event) -> None:
    missing = event.pk + 1_000_000

    assert change_window_closed(missing, today=END_DATE)


def test_window_closed_after_reads_nothing(
    django_assert_num_queries: Any,
) -> None:
    with django_assert_num_queries(0):
        assert not window_closed_after(END_DATE, LAST_OPEN_DAY)
        assert window_closed_after(END_DATE, LAST_OPEN_DAY + timedelta(days=1))
