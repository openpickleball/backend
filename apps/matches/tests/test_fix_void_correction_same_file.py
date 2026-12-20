"""A voided row corrected to the scores of another row of its file (#712).

The file told the two rows apart only by their scores. A correction that
gives both the same scores takes that away, so the Organizer needs match
numbers, as for a row it uploads or corrects. Made-up data only.
"""

import pytest

from apps.matches.models import Match, MatchFormat
from apps.matches.services import DuplicateMatchError
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    ResultsSheet,
    an_event,
    four_players,
    member_of,
)
from apps.matches.tests.void_dispute_builders import organizer_void
from apps.matches.workflow import correct_voided_match, dispute_void

pytestmark = pytest.mark.django_db


def test_a_voided_row_without_a_number_is_not_corrected_to_another_row() -> None:
    players = four_players()
    event = an_event()
    member = member_of(event)
    first, second = ResultsSheet(event, member, ((S1, None), (S2, None))).send_all(
        players
    )
    assert first is not None
    assert second is not None
    organizer_void(first, member)
    dispute_void(first, actor=players[0].account)

    with pytest.raises(DuplicateMatchError):
        correct_voided_match(
            first,
            actor=member,
            reason="Made-up reason.",
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=S2,
            played_on=WORKFLOW_PLAYED_ON,
        )

    assert set(Match.objects.counted()) == {second}
