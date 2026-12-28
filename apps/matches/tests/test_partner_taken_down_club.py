"""What a partner gets while a Club is taken down (#888, ADR 0171), as
``docs/partners/match-payload.md`` ("Naming a Club") says: the refusals of a
removed grant, voids still work, and a put back gives the grant back.
Requests go through Django's test client. Made-up data only.
"""

import json
import secrets
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.clubs.models import Club
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches.tests.factories import direct_application
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

MATCHES = "/api/v1/partner/matches"
PLAYED_ON = date(2026, 6, 1)
CORRECTION = {
    "played_on": PLAYED_ON.isoformat(),
    "format": "singles",
    "games": [{"team_a": 11, "team_b": 9}],
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def players() -> list[Player]:
    return PlayerFactory.create_batch(2)


def _call(
    application: PartnerApplication, method: str, path: str, body: Any = None
) -> tuple[int, Any]:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope="matches:read matches:write",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    response = Client().generic(
        method,
        path,
        data=b"" if body is None else json.dumps(body).encode(),
        content_type="application/json",
        headers={"Authorization": f"Bearer {raw}"},
    )
    return response.status_code, response.json() if response.content else None


def _payload(players: list[Player], external_id: str, **values: Any) -> dict[str, Any]:
    return {
        "external_id": external_id,
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "team_a": [{"code": players[0].public_code}],
        "team_b": [{"code": players[1].public_code}],
        "games": [{"team_a": 11, "team_b": 7}],
        **values,
    }


def _set_taken_down(club: Club, taken_down: bool) -> None:
    Club.objects.filter(pk=club.pk).update(
        taken_down_at=timezone.now() if taken_down else None
    )


def test_a_direct_match_at_a_taken_down_club(players: list[Player]) -> None:
    app = direct_application(trial=False)
    club: Club = ClubApplicationGrantFactory.create(application=app).club
    direct = {"match_type": "league", "club": club.public_code}
    status, match = _call(app, "POST", MATCHES, _payload(players, "one", **direct))
    assert status == 201, match
    path = f"{MATCHES}/{match['code']}"

    _set_taken_down(club, True)

    other = PlayerFactory.create_batch(2)
    new = _payload(other, "two", **direct)
    status, body = _call(app, "POST", MATCHES, new)
    assert (status, body["code"]) == (403, "forbidden")
    assert _call(app, "PATCH", path, CORRECTION)[0] == 404
    assert _call(app, "POST", f"{path}/vouch")[0] == 404
    assert _call(app, "GET", path)[1]["club"] == club.public_code
    assert _call(app, "GET", "/api/v1/partner/clubs")[1]["count"] == 0

    _set_taken_down(club, False)

    assert _call(app, "GET", "/api/v1/partner/clubs")[1]["count"] == 1
    assert _call(app, "POST", MATCHES, new)[0] == 201

    _set_taken_down(club, True)

    assert _call(app, "DELETE", path)[0] == 204


def test_an_event_match_at_a_taken_down_club(players: list[Player]) -> None:
    app = approved_application()
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=app)
    club = ClubFactory.create()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    event = EventFactory.create(
        organizer=organizer, club=club, start_date=PLAYED_ON, end_date=PLAYED_ON
    )
    at_event = {"event": event.public_code}
    status, match = _call(app, "POST", MATCHES, _payload(players, "one", **at_event))
    assert status == 201, match
    path = f"{MATCHES}/{match['code']}"

    _set_taken_down(club, True)

    other = PlayerFactory.create_batch(2)
    status, body = _call(app, "POST", MATCHES, _payload(other, "two", **at_event))
    assert (status, body["code"]) == (403, "forbidden")
    named = _payload(other, "three", **at_event, club=club.public_code)
    status, body = _call(app, "POST", MATCHES, named)
    assert (status, [error["code"] for error in body["errors"]]) == (
        422,
        ["unknown_club"],
    )
    assert _call(app, "PATCH", path, CORRECTION)[0] == 404
    assert _call(app, "DELETE", path)[0] == 204
