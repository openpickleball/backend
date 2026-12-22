"""An Event cannot be created, or moved, to end more than 30 days ago.

No match could be recorded with such an Event (#594, ADR 0133). Made-up
data only.
"""

from datetime import UTC, date, timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.admin import EventAdminForm
from apps.events.models import Event, EventKind
from apps.events.services import save_event
from apps.events.tests.factories import EventFactory
from apps.matches.tests.factories import MatchFactory

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

EVENTS = "/api/v1/organizer/events"
TOO_OLD = "The end date cannot be more than 30 days ago."


@pytest.fixture
def today(monkeypatch: pytest.MonkeyPatch) -> date:
    """The current UTC day, held still so midnight cannot change a result."""
    now = timezone.now().astimezone(UTC).replace(hour=12)
    monkeypatch.setattr(timezone, "now", lambda: now)
    return now.date()


@pytest.fixture
def organizer() -> Organizer:
    return verified_organizer()


@pytest.fixture
def member(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


@pytest.fixture
def member_client(member: User) -> Client:
    client = Client()
    client.force_login(member)
    return client


def _create(client: Client, organizer: Organizer, start: date, end: date) -> Any:
    return client.post(
        EVENTS,
        {
            "organizer": organizer.public_code,
            "name": "Made-up Spring Ladder",
            "kind": "league",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        },
        content_type="application/json",
    )


def _patch(client: Client, event: Event, body: dict[str, str]) -> Any:
    return client.patch(
        f"{EVENTS}/{event.public_code}", body, content_type="application/json"
    )


def _assert_too_old(response: Any) -> None:
    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert (error["field"], error["message"]) == ("body.end_date", TOO_OLD)


def _old_event(organizer: Organizer, today: date) -> Event:
    event: Event = EventFactory.create(
        organizer=organizer,
        start_date=today - timedelta(days=100),
        end_date=today - timedelta(days=90),
    )
    return event


def test_create_ended_31_days_ago_is_refused(
    member_client: Client, organizer: Organizer, today: date
) -> None:
    end = today - timedelta(days=31)
    _assert_too_old(_create(member_client, organizer, end, end))
    assert not Event.objects.exists()
    assert not AuditEvent.objects.filter(action="event.create").exists()


def test_create_ended_30_days_ago_is_accepted(
    member_client: Client, organizer: Organizer, today: date
) -> None:
    end = today - timedelta(days=30)
    assert _create(member_client, organizer, end, end).status_code == 201


def test_create_with_only_an_old_start_is_accepted(
    member_client: Client, organizer: Organizer, today: date
) -> None:
    start = today - timedelta(days=200)
    assert _create(member_client, organizer, start, today).status_code == 201


def test_patch_to_an_old_end_date_is_refused(
    member_client: Client, organizer: Organizer, today: date
) -> None:
    event = EventFactory.create(
        organizer=organizer, start_date=today - timedelta(days=60), end_date=today
    )
    old = today - timedelta(days=31)
    _assert_too_old(_patch(member_client, event, {"end_date": old.isoformat()}))
    event.refresh_from_db()
    assert event.end_date == today


def test_patch_of_an_old_event_that_keeps_its_end_date(
    member_client: Client, organizer: Organizer, today: date
) -> None:
    event = _old_event(organizer, today)
    body = {"name": "Made-up Fall Ladder", "end_date": event.end_date.isoformat()}
    assert _patch(member_client, event, body).status_code == 200


def test_patch_dates_of_an_old_event_with_a_match_is_still_409(
    member_client: Client, organizer: Organizer, today: date
) -> None:
    event = _old_event(organizer, today)
    MatchFactory.create(event=event, played_on=event.start_date)
    old = today - timedelta(days=80)
    response = _patch(member_client, event, {"end_date": old.isoformat()})
    assert response.status_code == 409


def test_admin_form_refuses_a_new_old_event(organizer: Organizer, today: date) -> None:
    end = (today - timedelta(days=31)).isoformat()
    form = EventAdminForm(
        {
            "name": "Made-up Fall Open",
            "kind": EventKind.TOURNAMENT,
            "organizer": organizer.pk,
            "start_date": end,
            "end_date": end,
        }
    )
    assert form.errors == {"end_date": [TOO_OLD]}


def test_old_dates_can_be_repaired_once_a_match_names_the_event(
    organizer: Organizer, member: User, today: date
) -> None:
    """Only the admin can do this, so a later correction fits the dates."""
    event = _old_event(organizer, today)
    MatchFactory.create(event=event, played_on=event.start_date)
    event.end_date = today - timedelta(days=80)
    save_event(event, actor=member)
    event.refresh_from_db()
    assert event.end_date == today - timedelta(days=80)


def test_moving_an_old_event_without_matches_to_another_old_date_is_refused(
    organizer: Organizer, member: User, today: date
) -> None:
    event = _old_event(organizer, today)
    event.end_date = today - timedelta(days=80)
    with pytest.raises(ValidationError) as caught:
        save_event(event, actor=member)
    assert caught.value.message_dict == {"end_date": [TOO_OLD]}
