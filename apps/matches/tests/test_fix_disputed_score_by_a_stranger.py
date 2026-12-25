"""A voided score comes back beside another by nobody's word (#712).

A dispute ended with a match voided, and another result of that day counts.
A sender that had nothing to do with the dispute sends both. The old score
is held with the other one, as any near copy was. Made-up data only.
"""

import pytest

from apps.matches.models import Match
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    ResultsSheet,
    an_event,
    attempt,
    direct_sender,
    event_sender,
    four_players,
    member_of,
)
from apps.matches.workflow import dispute_match, resolve_dispute

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("by", ["app", "file"])
def test_a_stranger_does_not_bring_a_voided_score_back_beside_another(
    by: str,
) -> None:
    players = four_players()
    event = an_event()
    member = member_of(event)
    app = event_sender(event)
    disputed = app.send(players, S1)
    dispute_match(disputed, actor=players[2].account)
    resolve_dispute(
        disputed,
        actor=member,
        outcome="voided",
        reason="Made-up reason.",
        as_organizer=True,
    )
    app.send(players, S2)
    assert Match.objects.counted().count() == 1

    if by == "app":
        stranger = direct_sender()
        for games in (S1, S2):
            attempt(lambda games=games: stranger.send(players, games))  # type: ignore[misc]
    else:
        other = an_event()
        rows = ((S1, None), (S2, None))
        ResultsSheet(other, member_of(other), rows).send_all(players)

    assert Match.objects.counted().count() <= 1
