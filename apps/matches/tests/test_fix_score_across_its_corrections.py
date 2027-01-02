"""A score that a dispute took away is read from the whole correction
chain (#712).

The disputed version may have had another date or another player, may have
been corrected with the same scores first, or may have been settled as
confirmed before the score was corrected. Its score comes back by nobody's
word all the same. Made-up data only.
"""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import pytest

from apps.matches.models import Match, MatchFormat
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import S1, S2, S3, Games, attempt
from apps.matches.tests.test_fix_score_after_its_dispute import (
    REASON,
    ROUTES,
    Again,
    Case,
)
from apps.matches.tests.void_dispute_builders import organizer_void
from apps.matches.workflow import (
    dispute_void,
    edit_match,
    resolve_dispute,
    restore_voided_match,
    withdraw_dispute,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

DAY = WORKFLOW_PLAYED_ON
DAY_BEFORE = DAY - timedelta(days=1)


@pytest.fixture
def case() -> Case:
    return Case()


def _swap(games: Games) -> Games:
    return tuple((b, a) for a, b in games)


def _sent(
    case: Case,
    games: Games,
    *,
    on: date = DAY,
    players: Sequence[Player] | None = None,
) -> Match:
    """The Event app's match, on any date and of any players."""
    lineup = players or case.players
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=lineup[:2],
        team_b=lineup[2:],
        games=games,
        played_on=on,
        submitted_by_application=case.app.application,
        external_id=f"made-up-{Match.objects.count()}-first",
        event=case.event,
    ).match


def _fixed(
    case: Case, match: Match, games: Games, *, on: date = DAY, swapped: bool = False
) -> Match:
    """The member's correction of ``match``, for the four players."""
    content: dict[str, Any] = case.content(games) | {"played_on": on}
    if swapped:
        content |= {
            "team_a": case.players[2:],
            "team_b": case.players[:2],
            "games": _swap(games),
        }
    return edit_match(
        match, actor=case.member, reason=REASON, as_organizer=True, **content
    )


def _confirmed(case: Case, match: Match) -> None:
    resolve_dispute(
        match, actor=case.member, outcome="confirmed", reason=REASON, as_organizer=True
    )


@pytest.mark.parametrize("again", ROUTES)
def test_the_disputed_version_had_another_date(again: Again, case: Case) -> None:
    match = _sent(case, case.bad, on=DAY_BEFORE)
    case.dispute(match)
    _fixed(case, match, case.good)
    assert case.counted_scores() == [case.good]

    again(case)

    case.check()


@pytest.mark.parametrize("again", ROUTES)
def test_the_disputed_version_had_a_wrong_player(again: Again, case: Case) -> None:
    wrong = [case.players[0], PlayerFactory.create(), *case.players[2:]]
    match = _sent(case, case.bad, players=wrong)
    case.dispute(match)
    _fixed(case, match, case.good)
    assert case.counted_scores() == [case.good]

    again(case)

    case.check()


@pytest.mark.parametrize("again", ROUTES)
def test_the_score_is_corrected_after_a_correction_that_kept_it(
    again: Again, case: Case
) -> None:
    match = _sent(case, case.bad)
    case.dispute(match)
    same = _fixed(case, match, case.bad)
    _fixed(case, same, case.good)
    assert case.counted_scores() == [case.good]

    again(case)

    case.check()


@pytest.mark.parametrize("again", ROUTES)
def test_the_score_is_corrected_after_the_dispute_ended_as_confirmed(
    again: Again, case: Case
) -> None:
    match = _sent(case, case.bad)
    case.dispute(match)
    _confirmed(case, match)
    _fixed(case, match, case.good)
    assert case.counted_scores() == [case.good]

    again(case)

    case.check()


def test_a_restored_match_does_not_bring_the_score_back(case: Case) -> None:
    case.file((case.bad, 1))
    first = Match.objects.get()
    organizer_void(first, case.member)
    case.file((case.bad, 2))
    second = Match.objects.exclude(pk=first.pk).get()
    case.dispute(second)
    _fixed(case, second, case.good)
    dispute_void(first, actor=case.players[0].account)

    attempt(lambda: restore_voided_match(first, actor=case.member, reason=REASON))

    case.check()


@pytest.mark.parametrize("on", [DAY, DAY_BEFORE])
def test_the_teams_changed_places_between_the_versions(on: date, case: Case) -> None:
    match = _sent(
        case, _swap(case.bad), on=on, players=[*case.players[2:], *case.players[:2]]
    )
    case.dispute(match)
    same = _fixed(case, match, case.bad, on=on)
    _fixed(case, same, case.good, swapped=True)
    assert Match.objects.counted().count() == 1

    attempt(lambda: case.app.send(case.players, case.bad))

    assert Match.objects.counted().count() <= 1


def test_several_corrections_hide_no_disputed_score(case: Case) -> None:
    match = _sent(case, case.bad, on=DAY_BEFORE)
    case.dispute(match)
    match = _fixed(case, match, case.bad, on=DAY_BEFORE)
    match = _fixed(case, match, S3)
    _fixed(case, match, case.good)

    attempt(lambda: case.app.send(case.players, case.bad))

    case.check()


def test_the_match_left_the_day_and_came_back(case: Case) -> None:
    match = _sent(case, case.bad)
    case.dispute(match)
    match = _fixed(case, match, case.good, on=DAY_BEFORE)
    _fixed(case, match, case.good)

    attempt(lambda: case.app.send(case.players, case.bad))

    case.check()


def test_the_match_left_the_day_for_good(case: Case) -> None:
    """What a dispute moved off the day is not sent again beside another."""
    match = _sent(case, case.bad)
    case.dispute(match)
    _fixed(case, match, case.bad, on=DAY_BEFORE)
    case.app.send(case.players, case.good)

    attempt(lambda: case.app.send(case.players, case.bad))

    on_the_day = Match.objects.counted().filter(played_on=DAY)
    assert on_the_day.count() <= 1


# What must stay: a score that still stands, and no dispute at all.


def test_a_correction_that_kept_the_scores_leaves_them_standing(case: Case) -> None:
    case.file((S1, 1))
    match = Match.objects.get()
    case.dispute(match)
    edit_match(
        match,
        actor=case.member,
        reason=REASON,
        as_organizer=True,
        location="Made-up court",
        **case.content(S1),
    )

    case.file((S1, 1), (S3, 2))

    assert case.counted_scores() == sorted([S1, S3])


@pytest.mark.parametrize("on", [DAY, DAY_BEFORE])
@pytest.mark.parametrize("disputed", [False, True])
def test_a_typo_that_no_dispute_took_away_changes_nothing(
    disputed: bool, on: date, case: Case
) -> None:
    match = _sent(case, S1, on=on)
    if disputed:
        case.dispute(match)
        withdraw_dispute(match, actor=case.players[2].account)
    edit_match(
        match,
        actor=case.app.application,
        **case.content(S2),
    )

    case.app.send(case.players, S1)

    assert case.counted_scores() == sorted([S1, S2])


def test_a_match_that_stood_beside_the_disputed_one_is_restored(case: Case) -> None:
    case.file((S1, 1), (S1, 2))
    first, second = Match.objects.order_by("pk")
    case.dispute(second)
    _fixed(case, second, S2)
    organizer_void(first, case.member)
    dispute_void(first, actor=case.players[0].account)

    restore_voided_match(first, actor=case.member, reason=REASON)

    assert Match.objects.counted().count() == 2
