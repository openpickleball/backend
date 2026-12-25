"""Two guards that must hold when Python drops its asserts (#712).

A match that repeats an earlier one is never written, whatever the caller
does with the plan that refuses it. And no hold ends on the word of a
sender that nobody can name. Made-up data only.
"""

import pytest

from apps.audit.models import AuditEvent
from apps.matches.models import (
    Game,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
)
from apps.matches.repeats import RepeatPlan
from apps.matches.services import (
    DuplicateMatchError,
    draft_match,
    insert_draft,
)
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    ResultsSheet,
    an_event,
    counted,
    direct_sender,
    four_players,
    member_of,
    open_holds,
)
from apps.matches.workflow import settle_restated
from apps.public_ids.models import IssuedCode

pytestmark = pytest.mark.django_db


def _rows() -> list[int]:
    return [
        model._default_manager.count()
        for model in (Match, MatchParticipant, Game, MatchFlag, IssuedCode, AuditEvent)
    ]


def test_a_refused_plan_writes_nothing() -> None:
    players = four_players()
    app = direct_sender()
    earlier = app.send(players, S1)
    draft = draft_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=S1,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=players[0].account,
        earliest=None,
    )
    before = _rows()

    with pytest.raises(ValueError, match="refused"):
        insert_draft(
            draft,
            RepeatPlan(refused_by=earlier, exact=(earlier,), repeat=1),
            status=MatchStatus.CONFIRMED,
        )

    assert _rows() == before


def test_a_claim_with_no_sender_ends_no_hold() -> None:
    players = four_players()
    event = an_event()
    direct_sender().send(players, S1)
    ResultsSheet(event, member_of(event), [(S2, None)]).send(players, 0)
    assert (counted(), open_holds()) == (0, 1)
    with pytest.raises(DuplicateMatchError) as refused:
        ResultsSheet(event, member_of(event), [(S1, None), (S2, None)]).send(players, 0)
    claim = refused.value.restated
    assert claim is not None
    sender = claim.match.submitted_by_user
    before = _rows()

    claim.match.submitted_by_user = None
    settle_restated(refused.value)

    assert (counted(), open_holds()) == (0, 1)
    assert _rows() == before

    # The same claim with its sender ends the hold.
    claim.match.submitted_by_user = sender
    settle_restated(refused.value)
    assert (counted(), open_holds()) == (2, 0)
