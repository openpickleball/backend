"""What the duplicate rules see of a day's open flags (#760).

They ask one day object, which reads the stored flags, or the ones that a
results file's preview keeps in memory. Both must answer alike, and a flag
that a refused submission settles counts as ended for what is judged after
it. Made-up data only.
"""

import itertools

import pytest

from apps.matches.models import Match, open_duplicate_flags
from apps.matches.repeats import Claim, DayLedger, _Day
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import S1, S2, S3, direct_sender, four_players
from apps.players.models import Player

pytestmark = pytest.mark.django_db


def _day(players: list[Player], *, in_memory: bool) -> _Day:
    one, two, three, four = (player.pk for player in players)
    teams = frozenset({frozenset({one, two}), frozenset({three, four})})
    ledger = DayLedger.load([(teams, WORKFLOW_PLAYED_ON)]) if in_memory else None
    return _Day(
        Claim(
            match=Match(played_on=WORKFLOW_PLAYED_ON),
            keys_a=(one, two),
            keys_b=(three, four),
            acting=None,
            ledger=ledger,
        )
    )


@pytest.mark.parametrize("in_memory", [False, True], ids=["stored", "in memory"])
def test_a_cleared_flag_is_ended_and_the_others_stay(in_memory: bool) -> None:
    players, app = four_players(), direct_sender()
    app.send(players, S1, "made-up-1")
    app.send(players, S2, "made-up-2")
    direct_sender().send(players, S3)
    day = _day(players, in_memory=in_memory)
    first, second, other = day.live

    pairs = {
        frozenset(pair)
        for pair in open_duplicate_flags().values_list("match_id", "duplicate_of_id")
    }
    assert pairs == {frozenset({other.pk, first.pk}), frozenset({other.pk, second.pk})}
    for one, two in itertools.permutations(day.live, 2):
        flag = day.flag(one, two)
        expected = frozenset({one.pk, two.pk}) in pairs
        assert day.flagged(one, two) == (flag is not None) == expected
        if flag is not None:
            # The later match has the flag, as when it is stored.
            assert (flag.match_id, flag.duplicate_of) == (
                other.pk,
                first if first in (one, two) else second,
            )

    ended = day.flag(first, other)
    assert ended is not None
    day.clear(ended)

    assert not day.flagged(first, other)
    assert not day.flagged(other, first)
    assert day.flag(first, other) is None
    assert day.flagged(second, other)
