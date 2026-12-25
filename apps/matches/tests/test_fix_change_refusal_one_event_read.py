"""``organizer_change_refusal`` reads the Event's trial and end date once (#585).

Before #585 it read the Organizer's trial end and the Event's end date in
one query. The helper refactor must keep that: a second read could find
the Event gone (deleted after the first read) and answer
``WINDOW_CLOSED`` where the one read answers from the row it got. This
test deletes the Event right after the read that takes the trial end and
expects the answer that read's row gives. Made-up data only.
"""

from datetime import date, timedelta
from typing import Any

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import permissions
from apps.matches.permissions import (
    ORGANIZER_CHANGE_WINDOW_DAYS,
    organizer_change_refusal,
)

pytestmark = pytest.mark.django_db

END_DATE = date(2026, 6, 30)
WITHIN = END_DATE + timedelta(days=ORGANIZER_CHANGE_WINDOW_DAYS)


class _Row:
    """The first row of a values() read, already fetched."""

    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def first(self) -> dict[str, Any] | None:
        return self._row


class _Vanishing:
    """A queryset that deletes its Event right after the trial end read."""

    def __init__(self, queryset: Any) -> None:
        self._queryset = queryset

    def values(self, *fields: str) -> Any:
        result = self._queryset.values(*fields)
        if "organizer__trial_ended_at" not in fields:
            return result
        row = result.first()
        Event.objects.filter(pk__in=self._queryset.values("pk")).delete()
        return _Row(row)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._queryset, name)


class _VanishingManager:
    def filter(self, *args: Any, **kwargs: Any) -> _Vanishing:
        return _Vanishing(Event.objects.filter(*args, **kwargs))


class _VanishingEvent:
    objects = _VanishingManager()


def test_the_answer_comes_from_one_read_of_the_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event: Event = EventFactory.create(
        organizer=verified_organizer(),
        start_date=date(2026, 5, 1),
        end_date=END_DATE,
    )
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    assert organizer_change_refusal(member, event_id=event.pk, today=WITHIN) is None
    monkeypatch.setattr(permissions, "Event", _VanishingEvent)

    refusal = organizer_change_refusal(member, event_id=event.pk, today=WITHIN)

    assert not Event.objects.filter(pk=event.pk).exists()
    assert refusal is None
