"""A dispute that commits while ``void_match`` starts (#596).

``void_match`` checks the Organizer's rule and then reads the status. A
dispute that commits between the two makes a member who plays in the match
a member it refuses, so the answer is the refusal (the API's unknown-code
404), not a conflict that says the match is disputed. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest

from apps.audit.models import AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import verify
from apps.events.models import Event
from apps.matches import workflow
from apps.matches.models import Match, MatchStatus
from apps.matches.permissions import MatchActionDenied, manages_event_matches
from apps.matches.tests.test_organizer_event_matches import (
    REASON,
    _member,
    _record,
    _status,
    _void,
    signed_in,
)
from apps.matches.workflow import MatchStateError, dispute_match, void_match
from apps.players.models import Player

pytestmark = pytest.mark.django_db


def _after_the_first_check(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]
) -> None:
    """Run ``change`` once, right after the service's first check passed."""
    original = manages_event_matches
    ran: list[bool] = []

    def checking(*args: Any, **kwargs: Any) -> bool:
        allowed = original(*args, **kwargs)
        if not ran:
            assert allowed
            ran.append(True)
            change()
        return allowed

    monkeypatch.setattr(workflow, "manages_event_matches", checking)


def _dispute(match: Match, player: Player) -> None:
    dispute_match(Match.objects.get(pk=match.pk), actor=player.account)


def test_the_service_refuses_a_playing_member(
    monkeypatch: pytest.MonkeyPatch, event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    member = _member(event, players[0].account)
    _after_the_first_check(monkeypatch, lambda: _dispute(match, players[2]))

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _status(match) == MatchStatus.DISPUTED


def test_the_api_answers_the_playing_member_with_404(
    monkeypatch: pytest.MonkeyPatch, event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    client = signed_in(_member(event, players[0].account))
    written = AuditEvent.objects.count()
    _after_the_first_check(monkeypatch, lambda: _dispute(match, players[2]))

    response = _void(client, match)

    unknown = client.post(
        "/api/v1/organizer/matches/M-0000-0000-0000/void",
        {"reason": REASON},
        content_type="application/json",
    )
    assert response.status_code == 404
    assert response.content == unknown.content
    # The refusal rolls back the request's transaction, and with it the
    # dispute this test wrote on the same connection.
    assert _status(match) == MatchStatus.CONFIRMED
    assert AuditEvent.objects.count() == written


def test_another_member_still_settles_it(
    monkeypatch: pytest.MonkeyPatch, event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    _after_the_first_check(monkeypatch, lambda: _dispute(match, players[2]))

    void_match(match, actor=_member(event), reason=REASON, as_organizer=True)

    assert _status(match) == MatchStatus.VOIDED


def test_a_trial_that_starts_then_is_still_a_state_error(
    monkeypatch: pytest.MonkeyPatch, event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    member = _member(event)

    def change() -> None:
        _dispute(match, players[2])
        organizer = event.organizer
        assert organizer.verified_by is not None
        unverify_organizer(organizer, actor=organizer.verified_by)
        verify(Organizer.objects.get(pk=organizer.pk), trial=True)

    _after_the_first_check(monkeypatch, change)

    with pytest.raises(MatchStateError):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _status(match) == MatchStatus.DISPUTED
