"""A score that a dispute took away does not come back by word (#712).

The dispute ended against the sender: its match was corrected, or voided.
The same sender's side then sends the old score again, under a new ID or
number, or in another file. It is held or refused, as any copy of the
live result, and never counts beside it on that side's word. Made-up data
only.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON, audit_events_at
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    AppSender,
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
from apps.matches.workflow import (
    dispute_match,
    edit_match,
    expire_disputes_and_holds,
    resolve_dispute,
    void_match,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REASON = "Made-up reason."


class Case:
    """``bad`` is the disputed score, ``good`` the settled one."""

    bad: Games = S1
    good: Games = S2

    def __init__(self) -> None:
        self.players: list[Player] = four_players()
        self.event: Event = an_event()
        self.member: User = member_of(self.event)
        self.app: AppSender = event_sender(self.event)

    def content(self, games: Games) -> dict[str, Any]:
        return {
            "format": MatchFormat.DOUBLES,
            "team_a": self.players[:2],
            "team_b": self.players[2:],
            "games": games,
            "played_on": WORKFLOW_PLAYED_ON,
        }

    def file(self, *rows: tuple[Games, int | None], event: Event | None = None) -> None:
        ResultsSheet(event or self.event, self.member, rows).send_all(self.players)

    def dispute(self, match: Match) -> None:
        dispute_match(match, actor=self.players[2].account)

    def correct(self, match: Match) -> None:
        edit_match(
            match,
            actor=self.member,
            reason=REASON,
            as_organizer=True,
            **self.content(self.good),
        )

    def counted_scores(self) -> list[Games]:
        return sorted(
            tuple(
                (game.team_a_score, game.team_b_score)
                for game in match.games.order_by("game_number")
            )
            for match in Match.objects.counted()
        )

    def check(self) -> None:
        """The bad score does not count beside the good one."""
        assert len(self.counted_scores()) <= 1


@pytest.fixture
def case() -> Case:
    return Case()


Again = Callable[[Case], object]


def _new_id(case: Case) -> None:
    attempt(lambda: case.app.send(case.players, case.bad))


def _file(case: Case) -> None:
    case.file((case.bad, None), (case.good, None))


def _file_new_number(case: Case) -> None:
    case.file((case.good, 1), (case.bad, 7))


def _other_event(case: Case) -> None:
    event: Event = EventFactory.create(organizer=case.event.organizer)
    case.file((case.bad, None), (case.good, None), event=event)


def _other_app_both(case: Case) -> None:
    app = event_sender(case.event)
    attempt(lambda: app.send(case.players, case.bad))
    attempt(lambda: app.send(case.players, case.good))


def _other_events_files_in_turn(case: Case) -> None:
    event: Event = EventFactory.create(organizer=case.event.organizer)
    case.file((case.bad, None), event=event)
    case.file((case.good, None), event=event)


ROUTES = [
    _new_id,
    _file,
    _file_new_number,
    _other_event,
    _other_app_both,
    _other_events_files_in_turn,
]


@pytest.mark.parametrize("again", ROUTES)
@pytest.mark.parametrize("first_by", ["app", "file"])
def test_a_corrected_score_does_not_come_back_beside_the_correction(
    first_by: str, again: Again, case: Case
) -> None:
    if first_by == "app":
        match = case.app.send(case.players, case.bad)
    else:
        case.file((case.bad, 1))
        match = Match.objects.get()
    case.dispute(match)
    case.correct(match)
    assert case.counted_scores() == [case.good]

    again(case)

    case.check()


def _resolved(case: Case, match: Match) -> None:
    resolve_dispute(
        match, actor=case.member, outcome="voided", reason=REASON, as_organizer=True
    )


def _expired(case: Case, match: Match) -> None:
    assert expire_disputes_and_holds() == 1


def _voided_by_sender(case: Case, match: Match) -> None:
    void_match(match, actor=case.member, reason=REASON, as_organizer=True)


@pytest.mark.parametrize("again", ROUTES)
@pytest.mark.parametrize("ended", [_resolved, _expired, _voided_by_sender])
def test_a_voided_score_does_not_come_back_beside_a_new_submission(
    ended: Callable[[Case, Match], None], again: Again, case: Case
) -> None:
    match = case.app.send(case.players, case.bad)
    with audit_events_at(timezone.now() - timedelta(days=60)):
        case.dispute(match)
    ended(case, match)
    assert Match.objects.get().status == MatchStatus.VOIDED
    case.app.send(case.players, case.good)
    assert case.counted_scores() == [case.good]

    again(case)

    case.check()


def test_the_voided_score_sent_first_holds_the_next_submission(case: Case) -> None:
    match = case.app.send(case.players, case.bad)
    case.dispute(match)
    _resolved(case, match)
    case.app.send(case.players, case.bad)

    case.app.send(case.players, case.good)

    case.check()


def test_a_voided_score_comes_back_once_not_twice(case: Case) -> None:
    match = case.app.send(case.players, case.bad)
    case.dispute(match)
    _resolved(case, match)

    for _ in range(2):
        attempt(lambda: case.app.send(case.players, case.bad))

    assert case.counted_scores() == [case.bad]


def test_another_match_is_not_corrected_to_the_disputed_score(case: Case) -> None:
    match = case.app.send(case.players, case.bad)
    other = case.app.send(case.players, S3)
    case.dispute(match)
    case.correct(match)
    assert case.counted_scores() == sorted([case.good, S3])

    edit_match(other, actor=case.app.application, **case.content(case.bad))

    case.check()


def test_an_unrelated_sender_does_not_bring_it_back_beside_the_correction(
    case: Case,
) -> None:
    match = case.app.send(case.players, case.bad)
    case.dispute(match)
    case.correct(match)
    app = direct_sender()

    attempt(lambda: app.send(case.players, case.bad))
    attempt(lambda: app.send(case.players, case.good))

    assert case.counted_scores() != sorted([case.good, case.bad])


def test_a_direct_apps_corrected_score_does_not_come_back(case: Case) -> None:
    app = direct_sender()
    match = app.send(case.players, case.bad)
    case.dispute(match)
    edit_match(match, actor=app.application, reason=REASON, **case.content(case.good))

    attempt(lambda: app.send(case.players, case.bad))

    case.check()


def test_a_report_named_apart_from_its_own_correction_is_held(case: Case) -> None:
    players = case.players
    first = confirm_report(report(players, case.bad), players)
    case.dispute(first)
    fixed = edit_match(
        first, actor=players[0].account, as_player=True, **case.content(case.good)
    )
    confirm_report(fixed, players)
    assert case.counted_scores() == [case.good]

    again = report(players, case.bad, separate_from=[fixed.public_code or ""])
    confirm_report(again, players)

    case.check()


def test_a_second_match_that_the_dispute_never_touched_still_counts(
    case: Case,
) -> None:
    match = case.app.send(case.players, case.bad)
    case.dispute(match)
    case.correct(match)

    # Another app of the Organizer sent both matches, neither disputed.
    event: Event = EventFactory.create(organizer=case.event.organizer)
    case.file((case.good, None), (S3, None), event=event)

    assert case.counted_scores() == sorted([case.good, S3])
