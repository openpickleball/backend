"""``MatchFlag.holds`` is ``holding_flag_q`` for one flag (#760).

The hold rule decides what counts (hard rule 8), and the results file
preview applies it to matches that are not stored. So the two forms are
compared over every pair of kinds, statuses, and scores, with and without
another trusted match that tells a report again. Made-up data only.
"""

import itertools

import pytest

from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchStatus,
    holding_flag_q,
)
from apps.matches.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

ONE, OTHER = "made-up-scores", "other-made-up-scores"


def _match(*, trusted: bool, status: MatchStatus, scores: str) -> Match:
    made: Match = MatchFactory.create(
        direct=trusted,
        status=status,
        fingerprint=scores,
        games=False,
        participants=False,
    )
    return made


def _flag(match: Match, earlier: Match) -> MatchFlag:
    return MatchFlag.objects.create(
        match=match, duplicate_of=earlier, reason=FlagReason.POSSIBLE_DUPLICATE
    )


def _told_again(flags: list[MatchFlag]) -> set[int]:
    return {flag.twins[0].pk for flag in flags if flag.twins is not None}


@pytest.mark.parametrize("twin", [False, True], ids=["alone", "twin-beside"])
def test_the_rule_for_one_flag_is_the_rule_in_sql(twin: bool) -> None:
    answers: set[bool] = set()
    kinds = itertools.product((True, False), repeat=2)
    statuses = list(itertools.product(MatchStatus, repeat=2))
    number = itertools.count()
    for (one, other), pair, equal in itertools.product(kinds, statuses, (True, False)):
        day = next(number)
        newer = _match(trusted=one, status=pair[0], scores=f"{ONE}-{day}")
        scores = ONE if equal else OTHER
        # Two live matches with equal scores differ by ``repeat``.
        earlier: Match = MatchFactory.create(
            direct=other,
            status=pair[1],
            fingerprint=f"{scores}-{day}",
            repeat=1,
            games=False,
            participants=False,
        )
        flag = _flag(newer, earlier)
        flags = [flag]
        if twin:
            beside: Match = MatchFactory.create(
                direct=True,
                status=MatchStatus.CONFIRMED,
                fingerprint=earlier.fingerprint,
                repeat=2,
                games=False,
                participants=False,
            )
            flags.append(_flag(beside, earlier))
        told_again = _told_again(flags)

        for held, beside_it, sides in (
            (newer, earlier, ("match", "duplicate_of")),
            (earlier, newer, ("duplicate_of", "match")),
        ):
            stored = MatchFlag.objects.filter(
                holding_flag_q(*sides), pk=flag.pk
            ).exists()
            answer = MatchFlag.holds(held, beside_it, told_again=told_again)
            assert answer == stored, (one, other, pair, equal, sides)
            answers.add(answer)
    assert answers == {True, False}
