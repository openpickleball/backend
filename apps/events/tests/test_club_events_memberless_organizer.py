"""An Organizer with no member leaves a Club's event list (#260, ADR 0147).

Account deletion removes the memberships and leaves the Organizer verified
and granted, so nobody is left to rename or delete its Events. Made-up
data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club, MemberRole, Organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


def _event_with_admin() -> tuple[Event, User]:
    """An Event of a verified, granted Organizer, and its only member."""
    club: Club = ClubFactory.create()
    organizer: Organizer = verified_organizer()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    admin: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=admin, role=MemberRole.ADMIN
    )
    event: Event = EventFactory.create(club=club, organizer=organizer)
    return event, admin


def _page(event: Event) -> Any:
    assert event.club is not None
    client = Client()
    client.force_login(UserFactory.create())
    response = client.get(f"/api/v1/clubs/{event.club.public_code}/events")
    assert response.status_code == 200
    return response.json()


def test_event_leaves_when_the_only_member_deletes_their_account() -> None:
    event, admin = _event_with_admin()
    assert _page(event)["count"] == 1

    delete_account(admin, actor=admin)

    event.organizer.refresh_from_db()
    assert event.organizer.verified_at is not None
    assert _page(event) == {"items": [], "count": 0}


def test_event_stays_while_a_match_manager_remains() -> None:
    event, admin = _event_with_admin()
    OrganizerMemberFactory.create(
        organizer=event.organizer, role=MemberRole.MATCH_MANAGER
    )

    delete_account(admin, actor=admin)

    page = _page(event)
    assert [item["code"] for item in page["items"]] == [event.public_code]
    assert page["count"] == 1
