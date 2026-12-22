"""An Event's Results Files, and its matches by file and status (#762).

A member of the Event's verified Organizer lists the Event's results
files (``list_event_results_files``) and filters the Event's matches by
file and by status (``list_event_matches``). Anyone else gets the same
404 as an unknown Event. Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches.results_files import process_results_file
from apps.matches.tests.results_file_builders import row, upload
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

ORGANIZER = "/api/v1/organizer"


def _member(event: Event, *, role: str = MemberRole.ADMIN, **kwargs: Any) -> User:
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=event.organizer, account=member, role=role, **kwargs
    )
    return member


@pytest.fixture
def member(event: Event) -> User:
    return _member(event)


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _row(*, played_on: str = "2026-06-01", label: str = "") -> list[str]:
    """A singles row of two new players."""
    cells = row(PlayerFactory.create(), PlayerFactory.create(), 5)
    cells[2] = label
    cells[3] = played_on
    return cells


def _matches(client: Client, event: Event | str, **query: Any) -> Any:
    code = event if isinstance(event, str) else event.public_code
    return client.get(f"{ORGANIZER}/events/{code}/matches", query)


# The label of a match.


def test_each_match_has_its_event_label(event: Event, member: User) -> None:
    rows = [_row(label="Made-up Round 1"), _row()]
    process_results_file(upload(member, event, rows).pk)

    response = _matches(_client(member), event)

    assert response.status_code == 200
    labels = [item["event_label"] for item in response.json()["items"]]
    assert sorted(labels) == ["", "Made-up Round 1"]
