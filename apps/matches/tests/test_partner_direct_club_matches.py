"""A Club on a direct match through the partner API (#556, ADR 0128).

A match with no Event that names a Club is refused with one fixed 403
unless the Club grants the application, on the single endpoint, in a
bulk request, and in a bulk check, before any Player, Club, or platform
player link is read. Requests go through Django's test client and the
full middleware. Made-up data only.
"""

import secrets
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory
from apps.matches import api as matches_api
from apps.matches import partner_submissions
from apps.matches.models import Match, MatchStatus, SubmissionBatch
from apps.matches.tests.factories import direct_application
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()

MATCHES = "/api/v1/partner/matches"
BULK = f"{MATCHES}/bulk"
CHECK = f"{BULK}/check"
PLAYED_ON = date(2026, 6, 1)
FORBIDDEN = {
    "code": "forbidden",
    "message": "You are not allowed to submit this match.",
    "errors": [],
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create(), PlayerFactory.create()]


def _headers(application: PartnerApplication) -> dict[str, str]:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope="matches:read matches:write",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return {"Authorization": f"Bearer {raw}"}


def _call(
    application: PartnerApplication, method: str, path: str, body: Any = None
) -> "Response":
    return Client().generic(
        method,
        path,
        data=b"" if body is None else _json(body),
        content_type="application/json",
        headers=_headers(application),
    )


def _json(body: Any) -> bytes:
    import json

    return json.dumps(body).encode()


def _payload(players: list[Player], club: str | None, **values: Any) -> dict[str, Any]:
    return {
        "external_id": "made-up-club-match-1",
        "match_type": "league",
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "team_a": [{"code": players[0].public_code}],
        "team_b": [{"code": players[1].public_code}],
        "games": [{"team_a": 11, "team_b": 7}],
        "club": club,
        **values,
    }


CORRECTION = {
    "played_on": PLAYED_ON.isoformat(),
    "format": "singles",
    "games": [{"team_a": 11, "team_b": 9}],
}


def _granted(application: PartnerApplication) -> Club:
    club: Club = ClubApplicationGrantFactory.create(application=application).club
    return club


def _suspended_grant(application: PartnerApplication) -> str:
    """A Club that grants another application."""
    return _granted(direct_application()).public_code


# The Club a refused submission names.
CLUBS: dict[str, Callable[[PartnerApplication], str]] = {
    "ungranted": lambda app: ClubFactory.create().public_code,
    "granted_to_another": _suspended_grant,
    "unknown": lambda app: "C-ZZZZ-ZZZZ",
    "malformed": lambda app: "made-up club",
    "empty": lambda app: "",
}


def _never(*args: object, **kwargs: object) -> Any:
    raise AssertionError("A refused submission was resolved.")


def _refusal(response: "Response", path: str) -> dict[str, Any]:
    """The error body of the one match sent, whatever the endpoint."""
    body: dict[str, Any] = response.json()
    if path == MATCHES:
        assert response.status_code == 403
        return body
    assert response.status_code == 200
    (failure,) = body["failed"]
    assert failure.pop("external_id") == "made-up-club-match-1"
    return dict(failure)


@pytest.mark.parametrize("path", [MATCHES, BULK, CHECK])
@pytest.mark.parametrize("club", CLUBS.values(), ids=CLUBS)
def test_every_refused_club_gets_the_same_403_before_any_lookup(
    club: Callable[[PartnerApplication], str],
    path: str,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = direct_application()
    _granted(app)
    body = _payload(players, club(app))
    monkeypatch.setattr(matches_api, "platform_player_resolver", _never)
    monkeypatch.setattr(partner_submissions, "resolve_submission", _never)

    response = _call(
        app, "POST", path, body if path == MATCHES else {"matches": [body]}
    )

    assert _refusal(response, path) == FORBIDDEN
    assert not Match.objects.exists()
    assert not SubmissionBatch.objects.exists()


@pytest.mark.parametrize("path", [MATCHES, BULK, CHECK])
def test_a_grant_without_direct_authority_gets_the_same_403(
    path: str, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = approved_application()
    body = _payload(players, _granted(app).public_code)
    monkeypatch.setattr(partner_submissions, "resolve_submission", _never)

    response = _call(
        app, "POST", path, body if path == MATCHES else {"matches": [body]}
    )

    assert _refusal(response, path) == FORBIDDEN


def test_a_granted_club_is_accepted_on_each_endpoint(players: list[Player]) -> None:
    app = direct_application()
    club = _granted(app).public_code
    more = [PlayerFactory.create(), PlayerFactory.create()]

    single = _call(app, "POST", MATCHES, _payload(players, club))
    body = {"matches": [_payload(more, club, external_id="made-up-club-match-2")]}
    checked = _call(app, "POST", CHECK, body)
    bulk = _call(app, "POST", BULK, body)

    assert single.status_code == 201, single.content
    assert single.json()["club"] == club
    assert checked.json()["failed"] == []
    assert len(checked.json()["passed"]) == 1
    assert bulk.json()["failed"] == []
    stored = Match.objects.select_related("club").order_by("pk")
    assert [match.club and match.club.public_code for match in stored] == [club, club]


def test_one_refused_club_in_a_bulk_request_stops_no_other_match(
    players: list[Player],
) -> None:
    app = direct_application()
    granted = _granted(app).public_code
    refused = ClubFactory.create().public_code
    more = [PlayerFactory.create(), PlayerFactory.create()]
    items = [
        _payload(players, refused, external_id="made-up-refused"),
        _payload(more, granted, external_id="made-up-kept"),
    ]

    data = _call(app, "POST", BULK, {"matches": items}).json()

    assert [item["external_id"] for item in data["succeeded"]] == ["made-up-kept"]
    assert [(item["external_id"], item["code"]) for item in data["failed"]] == [
        ("made-up-refused", "forbidden")
    ]


def test_after_the_grant_is_removed(players: list[Player]) -> None:
    app = direct_application(trial=False)
    club = _granted(app).public_code
    sent = _call(app, "POST", MATCHES, _payload(players, club))
    assert sent.status_code == 201
    path = f"{MATCHES}/{sent.json()['code']}"

    ClubApplicationGrant.objects.all().delete()

    again = _payload(players, club, external_id="made-up-club-match-2")
    assert _call(app, "POST", MATCHES, again).json() == FORBIDDEN
    # It still reads the match, with its Club.
    read = _call(app, "GET", path)
    assert read.status_code == 200
    assert read.json()["club"] == club
    # A correction and a vouch get the unknown match's 404.
    unknown = _call(app, "PATCH", f"{MATCHES}/M-ZZZZ-ZZZZ", CORRECTION)
    corrected = _call(app, "PATCH", path, CORRECTION)
    vouched = _call(app, "POST", f"{path}/vouch")
    assert unknown.status_code == 404
    for response in (corrected, vouched):
        assert response.status_code == 404
        assert response.json() == unknown.json()
    assert Match.objects.get().status == MatchStatus.CONFIRMED
    # A void takes its own result back.
    assert _call(app, "DELETE", path).status_code == 204
    assert Match.objects.get().status == MatchStatus.VOIDED


def test_a_correction_keeps_the_club_under_the_grant(players: list[Player]) -> None:
    app = direct_application(trial=False)
    club = _granted(app).public_code
    code = _call(app, "POST", MATCHES, _payload(players, club)).json()["code"]

    response = _call(app, "PATCH", f"{MATCHES}/{code}", CORRECTION)

    assert response.status_code == 200, response.content
    assert response.json()["club"] == club
    assert response.json()["code"] != code
