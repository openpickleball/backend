"""A settled dispute stays settled for a member who plays in it (#596).

A member may change a match they played in, but never overturn a dispute
another member settled on it: not after a confirmed outcome, not after a
dispute correction, and not by a correction that adds them. A dispute its
player withdrew settled nothing, so it does not count. Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.audit.models import AuditEvent
from apps.events.models import Event
from apps.matches.models import Match, MatchStatus
from apps.matches.tests.test_organizer_event_matches import (
    REASON,
    _body,
    _correct,
    _member,
    _record,
    _status,
    _void,
    signed_in,
)
from apps.matches.workflow import dispute_match, withdraw_dispute
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

LATER_GAMES = [{"team_a": 11, "team_b": 1}, {"team_a": 11, "team_b": 2}]


def _unknown(client: Client, action: str, body: dict[str, Any]) -> Any:
    return client.post(
        f"/api/v1/organizer/matches/M-0000-0000-0000/{action}",
        body,
        content_type="application/json",
    )


def _settled(event: Event, players: list[Player], settler: User, how: str) -> Match:
    """A match players[2] disputed and ``settler`` settled: the match that
    stands afterwards."""
    match = dispute_match(_record(event, players), actor=players[2].account)
    client = signed_in(settler)
    if how == "outcome":
        path, body = "resolve-dispute", {"outcome": "confirmed", "reason": REASON}
    else:
        path, body = "dispute-correction", _body(players, reason=REASON)
    response = client.post(
        f"/api/v1/matches/{match.public_code}/{path}",
        body,
        content_type="application/json",
    )
    assert response.status_code == 200, response.json()
    standing = Match.objects.get(public_code=response.json()["code"])
    assert standing.status == MatchStatus.CONFIRMED
    return standing


def _assert_refused(client: Client, match: Match, body: dict[str, Any]) -> None:
    written = AuditEvent.objects.count()
    matches = Match.objects.count()
    status = _status(match)

    corrected = _correct(client, match, body)
    voided = _void(client, match)

    assert corrected.status_code == voided.status_code == 404
    assert corrected.content == _unknown(client, "correction", body).content
    assert voided.content == _unknown(client, "void", {"reason": REASON}).content
    assert _status(match) == status
    assert AuditEvent.objects.count() == written
    assert Match.objects.count() == matches


@pytest.mark.parametrize("how", ["outcome", "correction"])
def test_a_playing_member_may_not_overturn_a_settled_dispute(
    event: Event, players: list[Player], how: str
) -> None:
    standing = _settled(event, players, _member(event), how)
    playing = signed_in(_member(event, players[0].account))

    _assert_refused(playing, standing, _body(players, reason=REASON, games=LATER_GAMES))


@pytest.mark.parametrize("how", ["outcome", "correction"])
def test_a_later_correction_does_not_reopen_it_to_the_playing_member(
    event: Event, players: list[Player], how: str
) -> None:
    other = _member(event)
    standing = _settled(event, players, other, how)
    again = _correct(
        signed_in(other), standing, _body(players, reason=REASON, games=LATER_GAMES)
    )
    assert again.status_code == 200, again.json()
    latest = Match.objects.get(public_code=again.json()["code"])

    playing = signed_in(_member(event, players[0].account))

    _assert_refused(playing, latest, _body(players, reason=REASON))


@pytest.mark.parametrize("how", ["outcome", "correction"])
def test_a_correction_may_not_add_the_member_to_a_settled_match(
    event: Event, players: list[Player], how: str
) -> None:
    standing = _settled(event, players, _member(event), how)
    newcomer = PlayerFactory.create()
    body = _body(players, reason=REASON, games=LATER_GAMES)
    body["team_b"] = [players[2].public_code, newcomer.public_code]
    client = signed_in(_member(event, newcomer.account))
    written = AuditEvent.objects.count()

    response = _correct(client, standing, body)

    assert response.status_code == 404
    assert response.content == _unknown(client, "correction", body).content
    assert _status(standing) == MatchStatus.CONFIRMED
    assert AuditEvent.objects.count() == written


@pytest.mark.parametrize("change", ["correct", "void"])
@pytest.mark.parametrize("how", ["outcome", "correction"])
def test_another_member_still_changes_a_settled_match(
    event: Event, players: list[Player], how: str, change: str
) -> None:
    other = _member(event)
    standing = _settled(event, players, other, how)
    client = signed_in(other)

    if change == "correct":
        body = _body(players, reason=REASON, games=LATER_GAMES)
        response = _correct(client, standing, body)
    else:
        response = _void(client, standing)

    assert response.status_code == 200, response.json()
    assert _status(standing) == MatchStatus.VOIDED


@pytest.mark.parametrize("change", ["correct", "void"])
def test_a_withdrawn_dispute_settles_nothing(
    event: Event, players: list[Player], change: str
) -> None:
    disputer = players[2].account
    match = dispute_match(_record(event, players), actor=disputer)
    withdraw_dispute(match, actor=disputer)
    client = signed_in(_member(event, players[0].account))

    if change == "correct":
        response = _correct(client, match, _body(players, reason=REASON))
    else:
        response = _void(client, match)

    assert response.status_code == 200, response.json()
    assert _status(match) == MatchStatus.VOIDED
