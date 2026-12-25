"""Nobody's word clears a hold against a disputed match (#712, ADR 0148).

A player disputes a match. A copy of it with slightly other scores must not
count beside it because some sender lists both, whoever sent either one.
Only a vouch, the end of the dispute, or the hold period decides. Made-up
data only.
"""

from collections.abc import Callable

import pytest

from apps.accounts.models import User
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, Match, MatchFlag, MatchFormat, MatchStatus
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    Games,
    ResultsSheet,
    an_event,
    attempt,
    confirm_report,
    direct_sender,
    event_sender,
    four_players,
    member_of,
    report,
)
from apps.matches.tests.void_dispute_builders import organizer_void
from apps.matches.workflow import (
    dispute_match,
    dispute_void,
    edit_match,
    restore_voided_match,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

# S1 as another scorekeeper wrote it down.
NEAR: Games = ((11, 7), (11, 8))
REASON = "Made-up reason."

Place = tuple[Event, User, list[Player]]


@pytest.fixture
def place() -> Place:
    event = an_event()
    return event, member_of(event), four_players()


def _other_event(event: Event) -> Event:
    made: Event = EventFactory.create(organizer=event.organizer)
    return made


def _by_file(place: Place, event: Event | None = None) -> Match:
    at, member, players = place
    [made] = ResultsSheet(event or at, member, ((S1, None),)).send_all(players)
    assert made is not None
    return made


def _by_other_event(place: Place) -> Match:
    return _by_file(place, _other_event(place[0]))


def _by_organizers_app(place: Place) -> Match:
    return event_sender(place[0]).send(place[2], S1)


def _by_stranger(place: Place) -> Match:
    return direct_sender().send(place[2], S1)


def _by_other_organizer(place: Place) -> Match:
    event = an_event()
    return _by_file((event, member_of(event), place[2]))


OTHERS = [_by_other_event, _by_organizers_app, _by_stranger, _by_other_organizer]


def _dispute(match: Match, players: list[Player]) -> None:
    dispute_match(match, actor=players[2].account)
    match.refresh_from_db()
    assert match.status == MatchStatus.DISPUTED


def _flagged(one: Match, other: Match) -> bool:
    return MatchFlag.objects.filter(
        match__in=(one, other),
        duplicate_of__in=(one, other),
        reason=FlagReason.POSSIBLE_DUPLICATE,
        resolved_at__isnull=True,
    ).exists()


@pytest.mark.parametrize("sent_by", OTHERS)
@pytest.mark.parametrize("numbers", [(None, None), (1, 2)], ids=["plain", "numbers"])
def test_a_file_does_not_clear_its_row_against_a_disputed_match(
    sent_by: Callable[[Place], Match], numbers: tuple[int | None, ...], place: Place
) -> None:
    event, member, players = place
    disputed = sent_by(place)
    _dispute(disputed, players)

    sheet = ResultsSheet(event, member, ((S1, numbers[0]), (NEAR, numbers[1])))
    same, near = sheet.send_all(players)

    assert same is None
    assert near is not None
    assert not near.is_counted()
    assert _flagged(near, disputed)


@pytest.mark.parametrize("sent_by", OTHERS)
@pytest.mark.parametrize("copy_by", ["file", "app"])
def test_a_refused_copy_does_not_clear_a_hold_against_a_disputed_match(
    copy_by: str, sent_by: Callable[[Place], Match], place: Place
) -> None:
    event, member, players = place
    disputed = sent_by(place)
    app = direct_sender()
    if copy_by == "app":
        near = app.send(players, NEAR)
    else:
        [made] = ResultsSheet(event, member, ((NEAR, None),)).send_all(players)
        assert made is not None
        near = made
    assert _flagged(near, disputed)
    _dispute(disputed, players)

    if copy_by == "app":
        assert attempt(lambda: app.send(players, S1)) is None
    else:
        rows = ((NEAR, None), (S1, None))
        assert ResultsSheet(event, member, rows).send_all(players) == [None, None]

    assert not near.is_counted()
    assert _flagged(near, disputed)


@pytest.mark.parametrize("sent_by", OTHERS)
def test_numbers_do_not_add_a_match_beside_a_disputed_one_with_its_scores(
    sent_by: Callable[[Place], Match], place: Place
) -> None:
    event, member, players = place
    _dispute(sent_by(place), players)

    sheet = ResultsSheet(event, member, ((S1, 1), (S1, 2)))

    assert sheet.send_all(players) == [None, None]
    assert not Match.objects.counted().exists()


@pytest.mark.parametrize("games", [S1, S2], ids=["same_scores", "other_scores"])
def test_a_report_named_apart_from_a_disputed_one_is_held_with_it(
    games: Games,
) -> None:
    players = four_players()
    first = report(players, S1)
    _dispute(first, players)

    second = report(players, games, separate_from=[first.public_code or ""])
    confirm_report(second, players)

    assert not second.is_counted()
    assert _flagged(second, first)


def test_a_file_does_not_clear_its_row_against_a_disputed_report(
    place: Place,
) -> None:
    event, _member, players = place
    # The uploader plays in the match, so the report refuses the equal row.
    member = member_of(event, players[0].account)
    reported = report(players, S1)
    _dispute(reported, players)

    same, near = ResultsSheet(event, member, ((S1, None), (NEAR, None))).send_all(
        players
    )

    assert same is None
    assert near is not None
    assert _flagged(near, reported)
    # A report that is not confirmed still stops no trusted match.
    assert near.is_counted()


def test_a_correction_beside_a_disputed_match_is_held_with_it() -> None:
    players = four_players()
    app = direct_sender()
    disputed, other = app.send(players, S1), app.send(players, S2)
    _dispute(disputed, players)
    assert other.is_counted()

    corrected = edit_match(
        other,
        actor=app.application,
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=NEAR,
        played_on=WORKFLOW_PLAYED_ON,
    )

    assert not corrected.is_counted()
    assert _flagged(corrected, disputed)


def test_a_restored_row_is_held_with_a_disputed_row_of_its_file(place: Place) -> None:
    event, member, players = place
    sheet = ResultsSheet(event, member, ((S1, 1), (S3, 2)))
    first, second = sheet.send_all(players)
    assert first is not None
    assert second is not None
    organizer_void(second, member)
    dispute_void(second, actor=players[0].account)
    _dispute(first, players)

    restored = restore_voided_match(second, actor=member, reason=REASON)

    assert not restored.is_counted()
    assert _flagged(restored, first)
