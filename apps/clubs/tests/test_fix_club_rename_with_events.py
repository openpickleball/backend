"""A Club named on Events or recorded matches, or chosen as a home club,
is not renamed by its admins (#230, #157).

Participants see a Club's name on trusted, recorded matches and Events,
so a Club admin's rename would change that text with no review, as a
verified Organizer's rename would (ADR 0054). While any Event or Match
names the Club, or any Player has it as their home club (whatever
their privacy settings), ``update_club`` refuses a change of ``name``
with ``Conflict`` (409); city and region may still change. The refusal
has one fixed text whatever the reason, so it never tells an admin that
a player chose the Club as their home club. Made-up data only.
"""

import json
from collections.abc import Callable, Iterator

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.club_self_service import update_club
from apps.clubs.models import Club
from apps.clubs.self_service import Conflict
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches.tests.factories import MatchFactory
from apps.players.models import Visibility
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

RENAME_REFUSED = (
    "This club's name is in use and cannot be changed here. "
    "Ask OPEN staff to rename it."
)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _admin_of(club: Club) -> User:
    admin: User = UserFactory.create()
    EmailAddress.objects.create(user=admin, email=admin.email, verified=True)
    enroll_totp(admin)
    ClubRoleFactory.create(club=club, account=admin)
    return admin


def _with_event() -> Club:
    club = ClubFactory.create(name="Made-up Named Courts")
    organizer = verified_organizer()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    EventFactory.create(organizer=organizer, club=club)
    return club


def _with_match() -> Club:
    club = ClubFactory.create(name="Made-up Named Courts")
    MatchFactory.create(club=club)
    return club


def _with_home_player() -> Club:
    club = ClubFactory.create(name="Made-up Named Courts")
    PlayerFactory.create(home_club=club)
    return club


def _with_private_home_player() -> Club:
    club = _with_home_player()
    privacy = club.home_players.get().privacy
    privacy.home_club_visibility = Visibility.PRIVATE
    privacy.save(update_fields=["home_club_visibility"])
    return club


@pytest.mark.parametrize(
    "make",
    [_with_event, _with_match, _with_home_player, _with_private_home_player],
)
def test_a_rename_is_refused_while_the_club_is_named(
    make: Callable[[], Club],
) -> None:
    club = make()
    admin = _admin_of(club)

    with pytest.raises(Conflict) as caught:
        update_club(club.pk, actor=admin, name="Made-up New Name")

    assert str(caught.value) == RENAME_REFUSED
    club.refresh_from_db()
    assert club.name == "Made-up Named Courts"
    assert not AuditEvent.objects.filter(action=AuditAction.CLUB_CHANGE).exists()


def test_city_and_region_still_change_and_an_unchanged_name_passes() -> None:
    club = _with_event()
    admin = _admin_of(club)

    changed = update_club(
        club.pk,
        actor=admin,
        name="  Made-up Named Courts ",
        city="Made-up New Town",
        region="NR",
    )

    assert changed is True
    club.refresh_from_db()
    assert (club.name, club.city, club.region) == (
        "Made-up Named Courts",
        "Made-up New Town",
        "NR",
    )


def test_the_api_answers_409_with_fixed_text() -> None:
    club = _with_event()
    admin = _admin_of(club)
    client = Client()
    client.force_login(admin)

    response = client.patch(
        f"/api/v1/clubs/{club.public_code}",
        data=json.dumps({"name": "Made-up New Name"}),
        content_type="application/json",
    )

    assert response.status_code == 409
    assert response.json()["message"] == RENAME_REFUSED


def test_a_rename_passes_once_the_last_home_club_link_is_gone() -> None:
    club = _with_home_player()
    admin = _admin_of(club)
    club.home_players.update(home_club=None)

    assert update_club(club.pk, actor=admin, name="Made-up New Name") is True
    club.refresh_from_db()
    assert club.name == "Made-up New Name"


def _rename_response(club: Club) -> tuple[int, bytes]:
    client = Client()
    client.force_login(_admin_of(club))
    response = client.patch(
        f"/api/v1/clubs/{club.public_code}",
        data=json.dumps({"name": "Made-up New Name"}),
        content_type="application/json",
    )
    return response.status_code, response.content


def test_the_refusal_does_not_say_which_reason_applies() -> None:
    event_only = _rename_response(_with_event())
    home_club_only = _rename_response(_with_private_home_player())

    assert event_only[0] == 409
    assert event_only == home_club_only
