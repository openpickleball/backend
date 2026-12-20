"""Corrections and restored matches beside another match of the same teams
and day (#712, ADR 0148). Made-up data only.

A correction that keeps the teams and the date keeps what was decided for
the match it replaces. One that changes either is judged from nothing, so
moving a match away and back never clears a hold.
"""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import pytest

from apps.events.models import Event
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.services import DuplicateMatchError
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    AppSender,
    Games,
    ResultsSheet,
    an_event,
    confirm_report,
    counted,
    direct_sender,
    event_sender,
    four_players,
    live,
    member_of,
    open_holds,
    report,
)
from apps.matches.tests.void_dispute_builders import organizer_void
from apps.matches.workflow import (
    correct_voided_match,
    dispute_match,
    dispute_void,
    edit_match,
    restore_voided_match,
    vouch_for_match,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REASON = "Made-up reason."
DAY_BEFORE = WORKFLOW_PLAYED_ON - timedelta(days=1)


@pytest.fixture
def players() -> list[Player]:
    return four_players()


@pytest.fixture
def event() -> Event:
    return an_event()


def _content(
    players: Sequence[Player], games: Games, played_on: date = WORKFLOW_PLAYED_ON
) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": games,
        "played_on": played_on,
    }


def _edit(
    sender: AppSender,
    match: Match,
    players: Sequence[Player],
    games: Games,
    played_on: date = WORKFLOW_PLAYED_ON,
) -> Match:
    return edit_match(
        match, actor=sender.application, **_content(players, games, played_on)
    )


@pytest.mark.parametrize("games", [S3, S2], ids=["other_scores", "the_same_scores"])
def test_a_correction_stays_beside_the_senders_other_match(
    games: Games, players: list[Player]
) -> None:
    app = direct_sender()
    first, second = app.send(players, S1), app.send(players, S2)

    corrected = _edit(app, first, players, games)

    assert set(Match.objects.counted()) == {corrected, second}
    assert corrected.repeat == (1 if games == S2 else 0)
    assert open_holds() == 0


def test_a_correction_stays_held_by_another_senders_match(
    players: list[Player],
) -> None:
    one, two = direct_sender(), direct_sender()
    first = one.send(players, S1)
    two.send(players, S2)

    _edit(one, first, players, S3)

    assert (counted(), live(), open_holds()) == (0, 2, 1)


def test_a_correction_to_the_scores_that_hold_it_is_refused(
    players: list[Player],
) -> None:
    one, two = direct_sender(), direct_sender()
    first = one.send(players, S1)
    two.send(players, S2)

    with pytest.raises(DuplicateMatchError):
        _edit(one, first, players, S2)

    first.refresh_from_db()
    assert first.status == MatchStatus.CONFIRMED


def test_a_correction_keeps_what_the_vouches_decided(players: list[Player]) -> None:
    one, two = direct_sender(), direct_sender()
    first, other = one.send(players, S1), two.send(players, S2)
    vouch_for_match(first, actor=one.application)
    vouch_for_match(other, actor=two.application)
    assert counted() == 2

    corrected = _edit(one, first, players, S3)

    assert set(Match.objects.counted()) == {corrected, other}


def test_moving_a_match_away_and_back_clears_nothing(players: list[Player]) -> None:
    one, two = direct_sender(), direct_sender()
    first = one.send(players, S1)
    two.send(players, S2)

    moved = _edit(one, first, players, S1, DAY_BEFORE)
    assert counted() == 2
    _edit(one, moved, players, S1)

    assert (counted(), open_holds()) == (0, 1)


def test_a_match_moved_onto_the_senders_other_one_is_judged_again(
    players: list[Player],
) -> None:
    app = direct_sender()
    first = app.send(players, S1)
    elsewhere = app.send([*players[:3], four_players()[0]], S2)

    _edit(app, elsewhere, players, S3)
    assert (counted(players), open_holds(players)) == (0, 1)

    third = app.send([*players[:3], four_players()[0]], S2)
    with pytest.raises(DuplicateMatchError):
        _edit(app, third, players, S1)
    assert live(players[:1]) == 3
    first.refresh_from_db()
    assert first.status == MatchStatus.CONFIRMED


def test_a_correction_to_a_pending_reports_scores_is_recorded(
    event: Event, players: list[Player]
) -> None:
    reported = report(players, S2)
    app = event_sender(event)
    trusted = app.send(players, S1)

    corrected = _edit(app, trusted, players, S2)

    assert set(Match.objects.counted()) == {corrected}
    confirm_report(reported, players)
    assert set(Match.objects.counted()) == {corrected}


def test_a_correction_keeps_its_match_number(
    event: Event, players: list[Player]
) -> None:
    member = member_of(event)
    sheet = ResultsSheet(event, member, ((S1, 4), (S2, 5)))
    first, _second = sheet.send_all(players)
    assert first is not None

    corrected = edit_match(
        first, actor=member, reason=REASON, as_organizer=True, **_content(players, S3)
    )

    assert corrected.match_number == 4
    assert counted() == 2
    # The old file again adds nothing: number 4 is taken.
    again = ResultsSheet(event, member, ((S1, 4), (S2, 5)))
    assert again.send_all(players) == [None, None]


def test_a_players_correction_keeps_another_match(players: list[Player]) -> None:
    first = report(players, S1)
    second = report(players, S1, separate_from=[first.public_code])
    assert second.another_match
    dispute_match(second, actor=players[2].account)

    corrected = edit_match(
        second, actor=players[2].account, as_player=True, **_content(players, S2)
    )
    assert corrected.another_match
    assert open_holds() == 0

    moved = edit_match(
        corrected,
        actor=players[2].account,
        as_player=True,
        **_content(players, S2, DAY_BEFORE),
    )
    assert not moved.another_match


def _voided_row(event: Event, players: list[Player]) -> tuple[Match, Match, Any]:
    """A file's two matches, the first one voided by the Organizer and the
    void disputed by a player."""
    member = member_of(event)
    first, second = ResultsSheet(event, member, ((S1, 1), (S2, 2))).send_all(players)
    assert first is not None
    assert second is not None
    organizer_void(first, member)
    dispute_void(first, actor=players[0].account)
    return first, second, member


def test_a_restored_row_counts_beside_the_files_other_match(
    event: Event, players: list[Player]
) -> None:
    first, second, member = _voided_row(event, players)

    restored = restore_voided_match(first, actor=member, reason=REASON)

    assert set(Match.objects.counted()) == {restored, second}
    assert restored.match_number == 1


def test_a_voided_row_corrected_to_the_other_rows_scores_counts(
    event: Event, players: list[Player]
) -> None:
    first, second, member = _voided_row(event, players)

    made = correct_voided_match(
        first, actor=member, reason=REASON, **_content(players, S2)
    )

    assert set(Match.objects.counted()) == {made, second}


def test_a_restored_match_is_held_by_another_senders(
    event: Event, players: list[Player]
) -> None:
    first, second, member = _voided_row(event, players)
    other = direct_sender().send(players, S3)
    assert counted() == 0

    restored = restore_voided_match(first, actor=member, reason=REASON)

    assert counted() == 0
    assert {restored, second, other} == set(
        Match.objects.exclude(status=MatchStatus.VOIDED)
    )


def test_a_restored_match_is_refused_by_another_senders_copy(
    event: Event, players: list[Player]
) -> None:
    first, _second, member = _voided_row(event, players)
    direct_sender().send(players, S1)

    with pytest.raises(DuplicateMatchError):
        restore_voided_match(first, actor=member, reason=REASON)


def test_a_restored_match_sets_a_report_aside(
    event: Event, players: list[Player]
) -> None:
    first, second, member = _voided_row(event, players)
    reported = report(players, S1)

    restored = restore_voided_match(first, actor=member, reason=REASON)
    confirm_report(reported, players)

    # The report is the restored match told again, so it holds no other.
    assert set(Match.objects.counted()) == {restored, second}
