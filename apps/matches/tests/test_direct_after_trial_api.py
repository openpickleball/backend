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
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import api as matches_api
from apps.matches import workflow
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchVouch
from apps.matches.services import record_match
from apps.matches.tests.factories import (
    confirmed_by_duplicate,
    direct_application,
    end_direct_trial_for_test,
)
from apps.matches.tests.test_partner_direct_matches import (
    BULK,
    MATCHES,
    PLAYED_ON,
    _fields,
    _headers,
    _never,
    _patch,
    _payload,
    _post,
    _token,
)
from apps.matches.workflow import confirm_match, dispute_match
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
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


# The same result sent again after the trial (criterion 7).


def _voided_trial_match(
    application: PartnerApplication, players: list[Player]
) -> Match:
    match = _sent(application, players)
    end_direct_trial_for_test(application)
    assert _void(application, match).status_code == 204
    return match


@pytest.mark.parametrize("games", [(11, 7), (11, 4)], ids=["same", "other_scores"])
@pytest.mark.parametrize("path", [MATCHES, BULK], ids=["single", "bulk"])
def test_a_voided_trial_match_sent_again_is_pending(
    path: str,
    games: tuple[int, int],
    in_trial: PartnerApplication,
    players: list[Player],
) -> None:
    _voided_trial_match(in_trial, players)
    item = _payload(players, games=[{"team_a": games[0], "team_b": games[1]}])
    body = item if path == MATCHES else {"matches": [item]}

    response = _post(in_trial, body, path=path)

    assert response.status_code == (201 if path == MATCHES else 200)
    again = Match.objects.get(external_id=item["external_id"])
    assert again.status == MatchStatus.PENDING
    assert again.application_trial is True


def test_a_new_match_after_the_trial_is_confirmed(
    in_trial: PartnerApplication, players: list[Player]
) -> None:
    _voided_trial_match(in_trial, players)

    response = _post(in_trial, _payload(players[2:]))

    assert response.status_code == 201
    assert response.json()["status"] == "confirmed"


# An exact duplicate of a player's pending self-report (criteria 1 and 2).


@pytest.fixture
def report(players: list[Player]) -> Match:
    """A player's pending singles match, as ``_payload`` sends it."""
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match


def test_a_report_the_app_confirmed_before_answers_200(
    trusted: PartnerApplication, players: list[Player], report: Match
) -> None:
    confirmed_by_duplicate(report, trusted, rule="direct_duplicate")
    swapped = _payload(
        players,
        team_a=[{"code": players[1].public_code}],
        team_b=[{"code": players[0].public_code}],
        games=[{"team_a": 7, "team_b": 11}],
    )
    for body in (swapped, swapped, _payload(players)):
        response = _post(trusted, body)

        assert response.status_code == 200
        data = response.json()
        assert data["code"] == report.public_code
        assert data["status"] == "confirmed"
        assert data["match_type"] == "self_reported"
        assert data["external_id"] == ""
        assert data["event"] is None

    assert Match.objects.count() == 1


def test_the_apps_match_is_recorded_beside_a_players_report(
    trusted: PartnerApplication, players: list[Player], report: Match
) -> None:
    """#712: an external ID says which match of the app's it is, so the
    report is never confirmed in its place."""
    response = _post(trusted, _payload(players))

    assert response.status_code == 201
    assert response.json()["held"] is False
    assert _status(report) == MatchStatus.PENDING
    own = Match.objects.get(submitted_by_application=trusted)
    assert set(Match.objects.counted()) == {own}


def test_in_its_trial_the_duplicate_of_a_report_is_a_409(
    in_trial: PartnerApplication, players: list[Player], report: Match
) -> None:
    response = _post(in_trial, _payload(players))

    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_match"
    assert "existing_code" not in response.json()["errors"][0]
    assert _status(report) == MatchStatus.PENDING


def test_a_bulk_match_is_recorded_beside_a_report(
    trusted: PartnerApplication, players: list[Player], report: Match
) -> None:
    response = _post(trusted, {"matches": [_payload(players)]}, path=BULK)

    assert response.json()["failed"] == []
    assert Match.objects.counted().get().submitted_by_application == trusted
    assert _status(report) == MatchStatus.PENDING


# Vouching (criteria 3 and 4).


def _vouch(application: PartnerApplication, match: Match) -> "Response":
    return _post(application, {}, path=f"{MATCHES}/{match.public_code}/vouch")


def _other_scores(players: list[Player]) -> Match:
    """A player's confirmed report of the same match with other scores."""
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=((11, 2),),
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match
    for player in players[:2]:
        confirm_match(match, actor=player.account)
    return match


def test_the_app_vouches_and_the_hold_ends(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _other_scores(players)
    match = _sent(trusted, players)
    assert not match.is_counted()
    for player in players[:2]:
        workflow.vouch_for_match(report, actor=player.account)

    response = _vouch(trusted, match)

    assert response.status_code == 200
    data = response.json()
    assert (data["code"], data["status"]) == (match.public_code, "confirmed")
    assert data["held"] is False
    assert str(report.public_code) not in response.content.decode()
    assert Match.objects.get(pk=match.pk).is_counted()
    assert Match.objects.get(pk=report.pk).is_counted()

    again = _vouch(trusted, match)
    assert (again.status_code, again.json()["code"]) == (409, "conflict")


def test_a_match_nothing_holds_or_a_voided_one_takes_no_vouch(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _sent(trusted, players)
    assert _vouch(trusted, match).status_code == 409
    assert _void(trusted, match).status_code == 204

    response = _vouch(trusted, match)

    assert (response.status_code, response.json()["code"]) == (409, "conflict")


@pytest.mark.parametrize("after", [False, True], ids=["in_trial", "after_trial"])
def test_a_trial_match_takes_no_app_vouch(
    after: bool, in_trial: PartnerApplication, players: list[Player]
) -> None:
    _other_scores(players)
    match = _sent(in_trial, players)
    if after:
        end_direct_trial_for_test(in_trial)

    response = _vouch(in_trial, match)

    assert (response.status_code, response.json()["code"]) == (409, "conflict")
    assert not MatchVouch.objects.exists()


def test_in_a_new_trial_an_older_match_takes_no_app_vouch(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    _other_scores(players)
    match = _sent(trusted, players)
    PartnerApplication.objects.filter(pk=trusted.pk).update(direct_trial_ended_at=None)

    response = _vouch(trusted, match)

    assert (response.status_code, response.json()["code"]) == (409, "conflict")
    assert not MatchVouch.objects.exists()


def test_every_other_match_is_the_unknown_code_404(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    report = _other_scores(players)
    of_another = _sent(direct_application(trial=False), players)
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=trusted)
    own_event_match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=((11, 5),),
        played_on=PLAYED_ON,
        event=EventFactory.create(organizer=organizer),
        submitted_by_application=trusted,
    ).match

    unknown = _post(trusted, {}, path=f"{MATCHES}/M-ZZZZZZZZ/vouch")
    assert unknown.status_code == 404
    for match in (report, of_another, own_event_match):
        response = _vouch(trusted, match)
        assert response.status_code == 404
        assert response.json() == unknown.json()
    assert not MatchVouch.objects.exists()


def test_without_the_approval_a_vouch_is_a_404(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    _other_scores(players)
    match = _sent(trusted, players)
    PartnerApplication.objects.filter(pk=trusted.pk).update(
        direct_approved_at=None, direct_approved_by=None, direct_trial_ended_at=None
    )

    assert _vouch(trusted, match).status_code == 404
    assert not MatchVouch.objects.exists()


def test_a_vouch_needs_the_write_scope(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    _other_scores(players)
    match = _sent(trusted, players)

    response = Client().post(
        f"{MATCHES}/{match.public_code}/vouch",
        {},
        content_type="application/json",
        headers={"Authorization": f"Bearer {_token(trusted, 'matches:read')}"},
    )

    assert (response.status_code, response.json()["code"]) == (
        403,
        "insufficient_scope",
    )
    assert not MatchVouch.objects.exists()
    assert _vouch(trusted, match).status_code == 200
    assert MatchVouch.objects.count() == 1


def test_a_bulk_resend_of_a_disputed_match_is_pending(
    trusted: PartnerApplication, players: list[Player]
) -> None:
    match = _disputed(trusted, players)
    assert _void(trusted, match, {"reason": REASON}).status_code == 204
    items = [
        _payload(players),
        _payload(players, games=[{"team_a": 11, "team_b": 1}]),
        _payload(players[2:]),
    ]

    response = _post(trusted, {"matches": items}, path=BULK)

    assert response.json()["failed"] == []
    statuses = [
        Match.objects.get(public_code=item["code"]).status
        for item in response.json()["succeeded"]
    ]
    assert statuses == ["pending", "pending", "confirmed"]
