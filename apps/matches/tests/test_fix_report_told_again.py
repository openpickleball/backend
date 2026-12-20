"""A player's report beside a trusted match with the same scores is one
match told twice (#712, ADR 0148). Made-up data only.

Such a report never counts and stands in nobody's way, and nothing that
happens to one of the two makes the same match count twice or lose its
place. R is a player's report, and T a trusted match.
"""

from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.utils import timezone

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.services import DuplicateMatchError
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    Games,
    ResultsSheet,
    an_event,
    confirm_report,
    direct_sender,
    event_sender,
    four_players,
    member_of,
    open_holds,
    report,
)
from apps.matches.tests.void_dispute_builders import organizer_void
from apps.matches.workflow import (
    MatchStateError,
    dispute_match,
    dispute_void,
    edit_match,
    expire_disputes_and_holds,
    restore_voided_match,
    vouch_for_match,
)
from apps.notifications.models import Notification
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REASON = "Made-up reason."
PERIOD = timedelta(days=settings.MATCH_DUPLICATE_HOLD_DAYS + 1)


@pytest.fixture
def players() -> list[Player]:
    return four_players()


@pytest.fixture
def event() -> Event:
    return an_event()


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


def _counted() -> set[Match]:
    return set(Match.objects.counted())


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _expire() -> int:
    return expire_disputes_and_holds(now=timezone.now() + PERIOD)


def _content(players: Sequence[Player], games: Games) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": games,
        "played_on": WORKFLOW_PLAYED_ON,
    }


def _file(
    event: Event,
    member: User,
    players: Sequence[Player],
    *rows: tuple[Games, int | None],
) -> list[Match]:
    """One results file whose rows are all recorded."""
    made = ResultsSheet(event, member, rows).send_all(players)
    assert all(made), "a row was refused"
    return [match for match in made if match is not None]


# F1


def test_vouches_never_make_the_match_and_its_report_both_count(
    players: list[Player],
) -> None:
    reported = report(players, S1)
    trusted = direct_sender().send(players, S1)
    confirm_report(reported, players)

    for match in (trusted, reported):
        for player in (players[0], players[2]):
            with suppress(MatchStateError):
                vouch_for_match(match, actor=player.account)

    assert _counted() == {trusted}


@pytest.mark.parametrize("side", ["trusted", "report"])
def test_a_vouch_for_one_match_told_twice_is_refused(
    side: str, players: list[Player]
) -> None:
    reported = report(players, S1)
    trusted = direct_sender().send(players, S1)
    confirm_report(reported, players)

    with pytest.raises(MatchStateError):
        vouch_for_match(
            trusted if side == "trusted" else reported, actor=players[0].account
        )


# F2


def _told_held(match: Match) -> int:
    return Notification.objects.filter(kind="match_held", match=match).count()


@pytest.mark.parametrize("games", [S1, S2], ids=["same_scores", "other_scores"])
def test_no_hold_notice_for_an_unconfirmed_report(
    games: Games,
    players: list[Player],
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        reported = report(players, games)
        trusted = direct_sender().send(players, S1)

    assert (_told_held(reported), _told_held(trusted)) == (0, 0)


def test_both_sides_get_the_hold_notice_once_the_report_is_confirmed(
    players: list[Player], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        reported = report(players, S2)
        trusted = direct_sender().send(players, S1)
    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(reported, players)

    assert (_told_held(reported), _told_held(trusted)) == (4, 4)


# F5 and F6


def test_a_report_is_not_corrected_into_the_files_other_row(
    event: Event, member: User, players: list[Player]
) -> None:
    reported = report(players, S1)
    _file(event, member, players, (S1, None), (S2, None))

    with pytest.raises(DuplicateMatchError):
        edit_match(
            reported,
            actor=players[0].account,
            as_player=True,
            **_content(players, S2),
        )


def test_a_report_whose_own_row_is_voided_holds_the_files_other_row(
    event: Event, member: User, players: list[Player]
) -> None:
    reported = report(players, S1)
    first, _second = _file(event, member, players, (S1, None), (S2, None))
    organizer_void(first, member)

    confirm_report(reported, players)

    assert _counted() == set()
    assert open_holds() == 1


# F7


def test_a_correction_does_not_repeat_the_senders_own_disputed_match(
    event: Event, players: list[Player]
) -> None:
    app = event_sender(event)
    first, second = app.send(players, S1), app.send(players, S2)
    dispute_match(first, actor=players[2].account)

    with pytest.raises(DuplicateMatchError):
        edit_match(second, actor=app.application, **_content(players, S1))

    assert _counted() == {second}


def test_a_restore_does_not_repeat_the_files_own_disputed_match(
    event: Event, member: User, players: list[Player]
) -> None:
    first, second = _file(event, member, players, (S1, 1), (S1, 2))
    organizer_void(first, member)
    dispute_void(first, actor=players[0].account)
    dispute_match(second, actor=players[2].account)

    with pytest.raises(DuplicateMatchError):
        restore_voided_match(first, actor=member, reason=REASON)


# F8


def test_a_second_report_is_not_lost_with_the_trusted_match(
    event: Event, players: list[Player]
) -> None:
    """The players said X and R are two matches. The app sent only R's."""
    other = confirm_report(report(players, S2), players)
    reported = report(players, S1, separate_from=[other.public_code])
    event_sender(event).send(players, S1)
    confirm_report(reported, players)

    _expire()
    _expire()

    assert _counted() == {other, reported}


# F9


def test_an_apps_second_match_is_not_refused_by_a_report_told_again(
    players: list[Player],
) -> None:
    app = direct_sender()
    reported = report(players, S1)
    first = app.send(players, S1)
    confirm_report(reported, players)

    second = app.send(players, S1)

    assert _counted() == {first, second}


def test_a_files_second_row_is_not_refused_by_a_report_told_again(
    event: Event, member: User, players: list[Player]
) -> None:
    sheet = ResultsSheet(event, member, ((S1, 1), (S1, 2)))
    reported = report(players, S1)
    first = sheet.send(players, 0)
    confirm_report(reported, players)

    second = sheet.send(players, 1)

    assert _counted() == {first, second}


# F10


def test_a_trusted_match_keeps_the_place_of_the_report_it_repeats(
    event: Event, players: list[Player]
) -> None:
    """The report is older than X, so X is the one the period voids."""
    reported = report(players, S1)
    other = direct_sender().send(players, S2)
    trusted = event_sender(event).send(players, S1)
    confirm_report(reported, players)

    _expire()
    _expire()

    assert _status(other) == MatchStatus.VOIDED
    assert _counted() == {trusted}


# F11


@pytest.mark.parametrize("sent_by", ["member", "application"])
def test_a_member_who_plays_never_sets_their_report_aside(
    sent_by: str, event: Event, member: User, players: list[Player]
) -> None:
    """The editor's word counts, not the one of who sent the match."""
    if sent_by == "member":
        [trusted] = _file(event, member, players, (S2, None))
    else:
        trusted = event_sender(event).send(players, S2)
    report(players, S1)
    editor = member_of(event, players[0].account)

    with pytest.raises(DuplicateMatchError):
        edit_match(
            trusted,
            actor=editor,
            reason=REASON,
            as_organizer=True,
            **_content(players, S1),
        )


# F12


def _restored(match: Match, member: User, players: list[Player]) -> Match:
    organizer_void(match, member)
    dispute_void(match, actor=players[0].account)
    return restore_voided_match(match, actor=member, reason=REASON)


@pytest.mark.parametrize("games", [S1, S2], ids=["same_scores", "other_scores"])
def test_a_restored_match_counts_beside_the_one_of_another_file(
    games: Games, event: Event, member: User, players: list[Player]
) -> None:
    sheet = ResultsSheet(event, member, ((S1, 1),))
    first = sheet.send(players, 0)
    second = ResultsSheet(event, member, ((S1, 1), (games, 2))).send(players, 1)

    restored = _restored(first, member, players)

    assert _counted() == {restored, second}


@pytest.mark.parametrize("games", [S1, S2], ids=["same_scores", "other_scores"])
def test_a_restored_match_counts_beside_the_apps_other_one(
    games: Games, event: Event, member: User, players: list[Player]
) -> None:
    app = event_sender(event)
    first, second = app.send(players, S1), app.send(players, games)

    restored = _restored(first, member, players)

    assert _counted() == {restored, second}


# C1


def test_a_report_told_again_holds_no_other_match(players: list[Player]) -> None:
    app = direct_sender()
    reported = report(players, S1)
    first = app.send(players, S1)
    confirm_report(reported, players)

    second = app.send(players, S2)
    assert _counted() == {first, second}

    _expire()
    assert _counted() == {first, second}
