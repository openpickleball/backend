"""A Club's Events at GET /api/v1/clubs/{code}/events (#260, ADR 0147).

Any signed-in Account reads ``list_club_events``. It shows only Events
whose Organizer is verified and granted by that Club now, and never says
who the Organizer is. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club, ClubOrganizerGrant, Organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.public_ids.codes import CodeType, generate
from config.api import api

pytestmark = pytest.mark.django_db

EMPTY = {"items": [], "count": 0}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create()
    return made


@pytest.fixture
def organizer(club: Club) -> Organizer:
    """A verified Organizer, out of its trial, that ``club`` granted."""
    return _organizer_of(club)


def _organizer_of(club: Club, *, trial: bool = False) -> Organizer:
    """A verified Organizer with one member, that ``club`` granted."""
    made = verified_organizer(trial=trial)
    OrganizerMemberFactory.create(organizer=made)
    ClubOrganizerGrantFactory.create(club=club, organizer=made)
    return made


def _url(code: str) -> str:
    return f"/api/v1/clubs/{code}/events"


def _get(club: Club, query: str = "", account: User | None = None) -> Any:
    """The list as a signed-in Account, with no role anywhere by default."""
    client = Client()
    client.force_login(account or UserFactory.create())
    return client.get(_url(club.public_code) + query)


def _codes(response: Any) -> list[str]:
    assert response.status_code == 200
    return [item["code"] for item in response.json()["items"]]


def test_account_with_no_role_reads_past_and_future_events_newest_first(
    club: Club, organizer: Organizer
) -> None:
    past = EventFactory.create(
        club=club,
        organizer=organizer,
        start_date=date(2020, 3, 1),
        end_date=date(2020, 3, 2),
    )
    future = EventFactory.create(
        club=club,
        organizer=organizer,
        kind="tournament",
        start_date=date(2100, 6, 1),
        end_date=date(2100, 6, 3),
    )

    response = _get(club)

    assert response.status_code == 200
    # The whole answer: nothing names the Organizer or a row id.
    assert response.json() == {
        "items": [
            {
                "code": future.public_code,
                "name": future.name,
                "kind": "tournament",
                "start_date": "2100-06-01",
                "end_date": "2100-06-03",
            },
            {
                "code": past.public_code,
                "name": past.name,
                "kind": "league",
                "start_date": "2020-03-01",
                "end_date": "2020-03-02",
            },
        ],
        "count": 2,
    }


def test_ties_on_start_date_newest_row_first(club: Club, organizer: Organizer) -> None:
    day = date(2026, 2, 1)
    first, second = (
        EventFactory.create(
            club=club, organizer=organizer, start_date=day, end_date=day
        )
        for _ in range(2)
    )

    assert _codes(_get(club)) == [second.public_code, first.public_code]


def test_shows_events_of_every_granted_organizer_once(
    club: Club, organizer: Organizer
) -> None:
    """Grants from other Clubs never repeat an Event."""
    other = _organizer_of(club)
    for _ in range(2):
        ClubOrganizerGrantFactory.create(organizer=organizer)
    events = [
        EventFactory.create(club=club, organizer=owner) for owner in (organizer, other)
    ]

    response = _get(club)

    assert sorted(_codes(response)) == sorted(event.public_code for event in events)
    assert response.json()["count"] == 2


def test_shows_an_event_of_an_organizer_in_its_trial(club: Club) -> None:
    organizer = _organizer_of(club, trial=True)
    event = EventFactory.create(club=club, organizer=organizer)

    assert _codes(_get(club)) == [event.public_code]


def test_leaves_out_an_unverified_organizers_event(club: Club) -> None:
    organizer = OrganizerFactory.create()
    OrganizerMemberFactory.create(organizer=organizer)
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    EventFactory.create(club=club, organizer=organizer)

    assert _get(club).json() == EMPTY


def test_event_leaves_with_the_clubs_grant_and_returns_with_it(
    club: Club, organizer: Organizer
) -> None:
    event = EventFactory.create(club=club, organizer=organizer)
    # Another Club's grant to the same Organizer does not count, nor does
    # this Club's grant to another Organizer.
    ClubOrganizerGrantFactory.create(organizer=organizer)
    ClubOrganizerGrantFactory.create(club=club, organizer=verified_organizer())
    ClubOrganizerGrant.objects.filter(club=club, organizer=organizer).delete()

    assert _get(club).json() == EMPTY

    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    assert _codes(_get(club)) == [event.public_code]


def test_leaves_out_events_at_another_club_or_none(
    club: Club, organizer: Organizer
) -> None:
    elsewhere = ClubFactory.create()
    ClubOrganizerGrantFactory.create(club=elsewhere, organizer=organizer)
    EventFactory.create(club=elsewhere, organizer=organizer)
    EventFactory.create(organizer=organizer)

    assert _get(club).json() == EMPTY


def test_needs_sign_in(club: Club) -> None:
    response = Client().get(_url(club.public_code))

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


@pytest.mark.parametrize(
    "code",
    [generate(CodeType.CLUB), "not-a-code", generate(CodeType.EVENT)],
    # Fixed ids: the codes are random, and xdist's workers must agree.
    ids=["unknown", "malformed", "event code"],
)
def test_unknown_or_malformed_code_is_404(code: str) -> None:
    client = Client()
    client.force_login(UserFactory.create())

    response = client.get(_url(code))

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_accepts_a_code_in_any_form(club: Club, organizer: Organizer) -> None:
    event = EventFactory.create(club=club, organizer=organizer)
    client = Client()
    client.force_login(UserFactory.create())

    for code in (club.public_code.lower(), club.public_code.replace("-", "")):
        assert _codes(client.get(_url(code))) == [event.public_code]


@pytest.mark.parametrize(
    "query", ["?limit=0", "?limit=101", "?offset=-1", "?offset=9223372036854775808"]
)
def test_paging_bounds(club: Club, query: str) -> None:
    assert _get(club, query).status_code == 422


def test_pages_and_counts_only_shown_events(club: Club, organizer: Organizer) -> None:
    for _ in range(3):
        EventFactory.create(club=club, organizer=organizer)
    EventFactory.create(club=club, organizer=OrganizerFactory.create())

    everything = _codes(_get(club))
    page = _get(club, "?limit=2&offset=2")

    assert len(everything) == 3
    assert _codes(page) == everything[2:]
    assert page.json()["count"] == 3


def test_query_count_does_not_grow_with_the_page(
    club: Club, organizer: Organizer
) -> None:
    account = UserFactory.create()

    def queries() -> int:
        with CaptureQueriesContext(
            connection,
        ) as captured:
            assert _get(club, account=account).status_code == 200
        return len(captured)

    EventFactory.create(club=club, organizer=organizer)
    one = queries()
    for _ in range(4):
        other = _organizer_of(club)
        EventFactory.create(club=club, organizer=other)

    assert queries() == one
    assert Event.objects.filter(club=club).count() == 5


def test_document_shows_exactly_the_five_fields() -> None:
    document = api.get_openapi_schema()
    operation = document["paths"]["/api/v1/clubs/{code}/events"]["get"]

    assert operation["operationId"] == "list_club_events"
    assert operation["tags"] == ["events"]
    schema = document["components"]["schemas"]["ClubEventOut"]
    assert set(schema["properties"]) == {
        "code",
        "name",
        "kind",
        "start_date",
        "end_date",
    }
