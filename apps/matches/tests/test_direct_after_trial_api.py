"""The partner API for direct matches after the application's trial
(#558, ADR 0128): corrections, voids, resends, confirming a player's
self-report, and vouching.

Requests go through Django's test client and the full middleware, with
made-up access tokens. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client

from apps.audit.models import AuditEvent
from apps.matches import api as matches_api
from apps.matches.models import Match, MatchStatus
from apps.matches.tests.factories import (
    direct_application,
    end_direct_trial_for_test,
)
from apps.matches.tests.test_partner_direct_matches import (
    MATCHES,
    PLAYED_ON,
    _fields,
    _headers,
    _never,
    _patch,
    _payload,
    _post,
)
from apps.matches.workflow import confirm_match, dispute_match
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

REASON = "Made-up reason."


@pytest.fixture
def in_trial() -> PartnerApplication:
    return direct_application()


@pytest.fixture
def trusted() -> PartnerApplication:
    return direct_application(trial=False)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def _sent(
    application: PartnerApplication, players: list[Player], **values: Any
) -> Match:
    response = _post(application, _payload(players, **values))
    assert response.status_code == 201, response.json()
    made: Match = Match.objects.get(public_code=response.json()["code"])
    return made


def _void(
    application: PartnerApplication, match: Match, body: dict[str, Any] | None = None
) -> "Response":
    return Client().delete(
        f"{MATCHES}/{match.public_code}",
        body or {},
        content_type="application/json",
        headers=_headers(application),
    )


def _correction(**values: Any) -> dict[str, Any]:
    return {
        "played_on": PLAYED_ON.isoformat(),
        "format": "singles",
        "games": [{"team_a": 11, "team_b": 3}],
        **values,
    }


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


# In the trial (criterion 5).


@pytest.mark.parametrize("body", [{}, {"reason": REASON}], ids=["plain", "reason"])
@pytest.mark.parametrize("status", ["pending", "confirmed", "disputed"])
def test_in_its_trial_a_change_is_a_409_before_any_player_lookup(
    status: str,
    body: dict[str, Any],
    in_trial: PartnerApplication,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = _sent(in_trial, players)
    if status == "confirmed":
        for player in players[:2]:
            confirm_match(match, actor=player.account)
    elif status == "disputed":
        dispute_match(match, actor=players[1].account)
    monkeypatch.setattr(matches_api, "platform_player_resolver", _never)
    before = (Match.objects.count(), AuditEvent.objects.count())

    for response in (
        _void(in_trial, match, body),
        _patch(in_trial, str(match.public_code), _correction(**body)),
        _patch(
            in_trial,
            str(match.public_code),
            _correction(team_a=[{"code": "P-ZZZZZZZZ"}], **body),
        ),
    ):
        assert response.status_code == 409
        assert response.json()["code"] == "conflict"

    assert (Match.objects.count(), AuditEvent.objects.count()) == before
    assert _status(match) == status


def test_after_its_trial_the_app_voids_a_match_sent_in_it(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    match = _sent(in_trial, players)
    end_direct_trial_for_test(in_trial)

    assert _void(in_trial, match).status_code == 204
    assert _status(match) == MatchStatus.VOIDED


# A disputed match, out of the trial (criterion 6).


def _disputed(application: PartnerApplication, players: list[Player]) -> Match:
    return dispute_match(_sent(application, players), actor=players[1].account)


def test_a_disputed_match_is_voided_with_a_reason(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)

    refused = _void(trusted, match)
    assert refused.status_code == 422
    assert _fields(refused) == {("body.reason", "reason_required")}
    assert _status(match) == MatchStatus.DISPUTED

    assert _void(trusted, match, {"reason": REASON}).status_code == 204
    assert _status(match) == MatchStatus.VOIDED


def test_a_correction_of_a_disputed_match_is_pending(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)
    code = str(match.public_code)

    refused = _patch(trusted, code, _correction())
    assert refused.status_code == 422
    assert _fields(refused) == {("body.reason", "reason_required")}

    response = _patch(trusted, code, _correction(reason=REASON))

    assert response.status_code == 200
    assert response.json()["status"] == "pending"
    assert _status(match) == MatchStatus.VOIDED
