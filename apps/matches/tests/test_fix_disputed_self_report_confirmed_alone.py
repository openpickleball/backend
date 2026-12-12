"""A player never confirms their own disputed result alone (#596).

Adding the exact result of a pending match to an Event confirms that
match (ADR 0013). A member who plays in it may do so, but not once a
dispute on it, or on a match it corrects, was settled or corrected away:
that would count a result the other team disputed, with no one else's
word. Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.audit.models import AuditEvent
from apps.events.models import Event
from apps.matches.models import Match, MatchStatus
from apps.matches.tests.test_organizer_event_matches import (
    _add,
    _body,
    _member,
    _status,
    signed_in,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

CORRECTED = [{"team_a": 11, "team_b": 1}, {"team_a": 11, "team_b": 2}]


def _post(client: Client, path: str, body: dict[str, Any] | None = None) -> Any:
    response = client.post(
        f"/api/v1/matches/{path}", body or {}, content_type="application/json"
    )
    assert response.status_code in (200, 201), response.json()
    return response.json()


def _corrected_self_report(
    players: list[Player], *, disputed: bool, withdrawn: bool = False
) -> Match:
    """players[0] reports a match and corrects it, players[2] disputing it
    in between: the pending correction, waiting for the other team."""
    reporter, opponent = (
        signed_in(players[0].account),
        signed_in(players[2].account),
    )
    code = _post(reporter, "", _body(players))["code"]
    if disputed:
        _post(opponent, f"{code}/dispute")
    if withdrawn:
        _post(opponent, f"{code}/withdraw-dispute")
    corrected = _post(reporter, f"{code}/correction", _body(players, games=CORRECTED))
    match = Match.objects.get(public_code=corrected["code"])
    assert match.status == MatchStatus.PENDING
    assert match.corrects is not None
    return match


def _playing_member(event: Event, players: list[Player]) -> User:
    return _member(event, players[0].account)


def test_a_playing_member_may_not_confirm_a_corrected_disputed_match_alone(
    event: Event, players: list[Player]
) -> None:
    client = signed_in(_playing_member(event, players))
    match = _corrected_self_report(players, disputed=True)
    written = AuditEvent.objects.count()

    response = _add(client, event, _body(players, games=CORRECTED))

    assert _status(match) == MatchStatus.PENDING
    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_match"
    assert AuditEvent.objects.count() == written
    assert Match.objects.count() == 2


@pytest.mark.parametrize("withdrawn", [False, True])
def test_a_playing_member_still_confirms_a_match_with_no_settled_dispute(
    event: Event, players: list[Player], withdrawn: bool
) -> None:
    client = signed_in(_playing_member(event, players))
    match = _corrected_self_report(players, disputed=withdrawn, withdrawn=withdrawn)

    response = _add(client, event, _body(players, games=CORRECTED))

    assert response.status_code == 200, response.json()
    assert response.json()["code"] == match.public_code
    assert _status(match) == MatchStatus.CONFIRMED


def test_another_member_confirms_the_corrected_disputed_match(
    event: Event, players: list[Player]
) -> None:
    client = signed_in(_member(event))
    match = _corrected_self_report(players, disputed=True)

    response = _add(client, event, _body(players, games=CORRECTED))

    assert response.status_code == 200, response.json()
    assert response.json()["code"] == match.public_code
    assert _status(match) == MatchStatus.CONFIRMED
