"""The preview of a results file gives the upload's report (#760).

Each case previews a file and then really uploads it on the same data, and
the two reports must be the same (``results_preview_builders.parity``). A
security-sensitive area (hard rule 8): the preview decides with the code
that decides for the upload. Made-up data only.
"""

import random
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from celery import Celery
from celery.app.task import Task
from django.db import DatabaseError, connection
from django.db.models.signals import (
    post_delete,
    post_save,
    pre_delete,
    pre_init,
    pre_save,
)
from django.dispatch import Signal
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import User
from apps.clubs.models import ClubOrganizerGrant
from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import results_files, services, tasks, workflow
from apps.matches.models import Match, MatchFlag, MatchFormat, SubmissionBatch
from apps.matches.permissions import MatchActionDenied, MatchPermissionDenied
from apps.matches.repeats import _Day
from apps.matches.results_files import preview_results_file
from apps.matches.services import (
    DuplicateMatchError,
    MatchValidationError,
    draft_match,
)
from apps.matches.signals import match_changed, match_confirmed
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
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
    singles_report,
)
from apps.matches.tests.results_preview_builders import (
    Report,
    a_row,
    csv_file,
    held,
    parity,
    results,
)
from apps.matches.tests.test_partner_bulk_check import _row_counts
from apps.matches.workflow import (
    MatchStateError,
    confirm_match,
    dispute_match,
    dispute_void,
    edit_match,
    resolve_dispute,
    restore_voided_match,
    void_match,
    vouch_for_match,
    withdraw_dispute,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate

pytestmark = pytest.mark.django_db

REASON = "Made-up reason."
Rows = list[tuple[Games, int | None]]


@pytest.fixture(autouse=True)
def no_queue() -> Iterator[Any]:
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


class Scene:
    """Four players, an Event, and the member who uploads."""

    def __init__(self, *, trial: bool = False, uploader_plays: bool = False) -> None:
        self.players: list[Player] = four_players()
        self.event: Event = an_event(trial=trial)
        account = self.players[0].account if uploader_plays else None
        self.member: User = member_of(self.event, account)

    def parity(self, rows: Rows) -> Report:
        """The upload's report of these matches of the four players."""
        content = csv_file([a_row(self.players, *row) for row in rows])
        error, stored = parity(self.member, self.event, content)
        assert error == ""
        return stored

    def sheet(self, rows: Rows, member: User | None = None) -> list[Match | None]:
        """An earlier results file of the same Event."""
        sheet = ResultsSheet(self.event, member or self.member, rows)
        return sheet.send_all(self.players)

    def content(self, games: Games) -> dict[str, Any]:
        return {
            "format": MatchFormat.DOUBLES,
            "team_a": self.players[:2],
            "team_b": self.players[2:],
            "games": games,
            "played_on": WORKFLOW_PLAYED_ON,
        }

    def void(self, match: Match) -> None:
        void_match(match, actor=self.member, reason=REASON, as_organizer=True)

    def correct(self, match: Match, games: Games) -> Match:
        return edit_match(
            match,
            actor=self.member,
            reason=REASON,
            as_organizer=True,
            **self.content(games),
        )


@pytest.fixture
def scene() -> Scene:
    return Scene()


# One row's own checks


def test_new_matches_are_recorded_and_name_no_code(scene: Scene) -> None:
    pair = [PlayerFactory.create(), PlayerFactory.create()]
    content = csv_file([a_row(scene.players, S1), a_row(pair, S2)])

    _error, stored = parity(scene.member, scene.event, content)

    assert results(stored) == ["recorded", "recorded"]
    assert held(stored) == [False, False]


def test_a_name_that_differs_is_a_warning(scene: Scene) -> None:
    content = csv_file(
        [
            a_row(scene.players, S1, names={2: "Another Made-up Name"}),
            a_row(scene.players, S1, names={1: "Another Made-up Name"}),
        ]
    )

    _error, stored = parity(scene.member, scene.event, content)

    assert results(stored) == ["recorded", "duplicate"]
    assert [row["warnings"][0]["columns"] for row in stored] == [
        ["playerB1"],
        ["playerA2"],
    ]


def test_an_unknown_and_an_inactive_player_fail_the_row(scene: Scene) -> None:
    inactive = PlayerFactory.create()
    inactive.account.is_active = False
    inactive.account.save(update_fields=["is_active"])
    unknown = a_row(scene.players, S1)
    unknown[5] = generate(CodeType.PLAYER)
    content = csv_file(
        [
            unknown,
            a_row([scene.players[0], inactive], S1),
            a_row(scene.players, S1),
        ]
    )

    _error, stored = parity(scene.member, scene.event, content)

    assert results(stored) == ["failed", "failed", "recorded"]
    assert [row["issues"][0]["code"] for row in stored[:2]] == ["unknown_player"] * 2


@pytest.mark.match_age_limit
def test_a_row_that_breaks_a_rule_fails_with_the_same_issue(scene: Scene) -> None:
    today = timezone.now().date()
    event = EventFactory.create(
        organizer=scene.event.organizer,
        start_date=today - timedelta(days=60),
        end_date=today - timedelta(days=2),
    )

    def on(days_ago: int) -> str:
        return (today - timedelta(days=days_ago)).isoformat()

    words = a_row(scene.players, S1, played_on=on(3))
    words[12] = "abc"
    rows = [
        words,
        a_row(scene.players, ((11, 11),), played_on=on(3)),
        a_row(scene.players, S1, played_on=on(31)),
        a_row(scene.players, S1, played_on=on(-5)),
        a_row(scene.players, S1, played_on=on(1)),
        a_row(scene.players, ((40_000, 39_998), (11, 2)), played_on=on(3)),
        a_row(scene.players, S1, 0, played_on=on(3)),
        a_row(scene.players, S1, played_on=on(3)),
    ]

    _error, stored = parity(scene.member, event, csv_file(rows))

    assert results(stored) == ["failed"] * 7 + ["recorded"]
    assert [row["issues"][0]["code"] for row in stored[:7]] == [
        "invalid_score",
        "tie",
        "too_old",
        "future_date",
        "outside_event_dates",
        "max_value",
        "invalid_match_number",
    ]


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"\xff\xfe", "not_utf8"),
        (b'"never closed', "malformed"),
        (b"a,b\n", "bad_header"),
        (csv_file([]), "no_rows"),
        (csv_file([["x"]] * 1001), "too_many_rows"),
    ],
    ids=["not_utf8", "malformed", "bad_header", "no_rows", "too_many_rows"],
)
def test_a_file_that_cannot_be_read_gives_its_error_and_no_rows(
    scene: Scene, content: bytes, code: str
) -> None:
    assert parity(scene.member, scene.event, content) == (code, [])


def test_the_file_options_apply_to_every_row(scene: Scene) -> None:
    content = csv_file(
        [a_row(scene.players, ((15, 14),)), a_row(scene.players, ((11, 7),))]
    )

    _error, stored = parity(
        scene.member,
        scene.event,
        content,
        game_target=15,
        win_by=1,
        score_cap=21,
        location="  Made-up Park  ",
    )

    assert results(stored) == ["recorded", "failed"]


def test_an_event_whose_club_gives_no_consent_refuses_each_row(scene: Scene) -> None:
    organizer = verified_organizer()
    club = ClubFactory.create()
    grant = ClubOrganizerGrant.objects.create(club=club, organizer=organizer)
    event = EventFactory.create(organizer=organizer, club=club)
    member = member_of(event)
    grant.delete()
    unknown = a_row(scene.players, S1)
    unknown[5] = generate(CodeType.PLAYER)
    content = csv_file([a_row(scene.players, S1, names={0: "Another Name"}), unknown])

    _error, stored = parity(member, event, content)

    assert [row["issues"][0]["code"] for row in stored] == [
        "forbidden",
        "unknown_player",
    ]
    assert stored[0]["warnings"]


# Rows that repeat or conflict with other rows of the file


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([(S1, None), (S1, None)], ["recorded", "duplicate"]),
        ([(S1, 1), (S1, 1)], ["recorded", "duplicate"]),
        ([(S1, 1), (S1, 2)], ["recorded", "recorded"]),
        ([(S1, 1), (S1, None)], ["recorded", "duplicate"]),
        ([(S1, None), (S1, 2)], ["recorded", "duplicate"]),
        ([(S1, 1), (S2, 1)], ["recorded", "duplicate"]),
        ([(S1, None), (S2, None)], ["recorded", "recorded"]),
        ([(S1, 2), (S1, 1), (S2, 3), (S1, 2)], ["recorded"] * 3 + ["duplicate"]),
    ],
)
def test_rows_of_one_file_are_compared_with_each_other(
    scene: Scene, rows: Rows, expected: list[str]
) -> None:
    stored = scene.parity(rows)

    assert results(stored) == expected
    assert held(stored) == [False] * len(rows)


def test_a_row_with_the_teams_swapped_is_the_same_match(scene: Scene) -> None:
    content = csv_file(
        [a_row(scene.players, S1), a_row(scene.players, S1, swapped=True)]
    )

    _error, stored = parity(scene.member, scene.event, content)

    assert results(stored) == ["recorded", "duplicate"]


def test_a_singles_row_that_repeats_an_earlier_one_is_a_duplicate(
    scene: Scene,
) -> None:
    pair = scene.players[:2]
    content = csv_file([a_row(pair, S1), a_row(pair, S1), a_row(pair, S2)])

    _error, stored = parity(scene.member, scene.event, content)

    assert results(stored) == ["recorded", "duplicate", "recorded"]


# Rows beside stored matches


@pytest.mark.parametrize("numbers", [(None, None), (1, 2)], ids=["plain", "numbered"])
@pytest.mark.parametrize("again", [(None, None), (1, 2), (2, 1), (3, 4)])
@pytest.mark.parametrize("by_another_member", [False, True])
def test_the_file_again(
    scene: Scene,
    numbers: tuple[int | None, int | None],
    again: tuple[int | None, int | None],
    by_another_member: bool,
) -> None:
    earlier = member_of(scene.event) if by_another_member else scene.member
    first = scene.sheet([(S1, numbers[0]), (S2, numbers[1])], earlier)

    stored = scene.parity([(S1, again[0]), (S2, again[1])])

    assert results(stored) == ["duplicate", "duplicate"]
    if not by_another_member and again == numbers:
        assert [row["match"] for row in stored] == [
            match.public_code for match in first if match is not None
        ]
    if by_another_member:
        assert [row["match"] for row in stored] == [None, None]


def test_a_duplicate_names_the_oldest_equal_match(scene: Scene) -> None:
    first, _second = scene.sheet([(S1, 1), (S1, 2)])
    assert first is not None

    [row] = scene.parity([(S1, None)])

    assert row["match"] == first.public_code


def test_rows_of_one_file_are_two_matches_where_the_list_does_not_say_so(
    scene: Scene,
) -> None:
    """Two stored matches share a number and their scores, which only a
    restored void and two vouches can make. So with the file's second one
    there are more of them than the file lists, and only their being in one
    file says that the rows of S1 and S3 are two matches."""
    [voided] = scene.sheet([(S1, 1)])
    assert voided is not None
    scene.void(voided)
    [beside] = scene.sheet([(S2, 1)])
    assert beside is not None
    dispute_void(voided, actor=scene.players[2].account)
    restored = restore_voided_match(voided, actor=scene.member, reason=REASON)
    for match in (restored, beside):
        vouch_for_match(match, actor=scene.member)
    scene.correct(beside, S1)

    stored = scene.parity([(S1, 1), (S1, 2), (S3, None)])

    assert results(stored) == ["duplicate", "recorded", "recorded"]
    assert held(stored) == [False, False, True]


def test_a_voided_file_may_be_sent_again(scene: Scene) -> None:
    for match in scene.sheet([(S1, 1), (S2, 2)]):
        assert match is not None
        scene.void(match)

    stored = scene.parity([(S1, 1), (S2, 2), (S1, 1)])

    assert results(stored) == ["recorded", "recorded", "duplicate"]


def test_a_later_second_number_needs_the_whole_list(scene: Scene) -> None:
    direct_sender().send(scene.players, S1)

    assert results(scene.parity([(S1, 2)])) == ["duplicate"]
    assert results(scene.parity([(S1, 1), (S1, 2)])) == ["duplicate", "recorded"]


@pytest.mark.parametrize("with_event", [True, False], ids=["event", "direct"])
def test_another_senders_match(scene: Scene, with_event: bool) -> None:
    app = event_sender(an_event()) if with_event else direct_sender()
    app.send(scene.players, S1)

    stored = scene.parity([(S2, None), (S3, None)])

    assert results(stored) == ["recorded", "recorded"]
    assert held(stored) == [True, True]


def test_another_senders_equal_match_stands_for_the_row(scene: Scene) -> None:
    direct_sender().send(scene.players, S1)

    stored = scene.parity([(S1, None), (S2, None)])

    assert results(stored) == ["duplicate", "recorded"]
    assert stored[0]["match"] is None


def test_a_duplicate_row_ends_an_earlier_hold(scene: Scene) -> None:
    """Another sender sent S1, so the Organizer's S2 was held. A file with S1
    says that the Organizer sent both, and ends that hold."""
    app = direct_sender()
    app.send(scene.players, S1)
    scene.sheet([(S2, 1)])
    assert Match.objects.counted().count() == 0

    stored = scene.parity([(S3, 3), (S1, 2)])

    assert results(stored) == ["recorded", "duplicate"]
    assert held(stored) == [False, False]
    assert Match.objects.counted().count() == 3


def test_a_report_told_again_does_not_count_against_the_list(scene: Scene) -> None:
    """The report and its twin are one match, which the file lists once."""
    report(scene.players, S1)
    [twin] = scene.sheet([(S1, None)])
    assert twin is not None

    stored = scene.parity([(S1, None), (S3, None)])

    assert results(stored) == ["duplicate", "recorded"]
    assert held(stored) == [False, False]


def _pending(scene: Scene, games: Games) -> None:
    report(scene.players, games, by=1)


def _confirmed(scene: Scene, games: Games) -> None:
    confirm_report(report(scene.players, games, by=1), scene.players)


def _disputed(scene: Scene, games: Games) -> None:
    dispute_match(report(scene.players, games, by=1), actor=scene.players[2].account)


def _told_again(scene: Scene, games: Games) -> None:
    report(scene.players, games, by=1)
    direct_sender().send(scene.players, games)


@pytest.mark.parametrize("uploader_plays", [False, True])
@pytest.mark.parametrize("trial", [False, True])
@pytest.mark.parametrize("state", [_pending, _confirmed, _disputed, _told_again])
def test_a_players_report(
    uploader_plays: bool, trial: bool, state: Callable[[Scene, Games], None]
) -> None:
    scene = Scene(trial=trial, uploader_plays=uploader_plays)
    state(scene, S1)

    scene.parity([(S2, 1), (S1, 2), (S1, 3), (S3, None)])


def test_a_report_the_uploader_played_in_refuses_its_scores() -> None:
    scene = Scene(uploader_plays=True)
    _pending(scene, S1)

    assert results(scene.parity([(S1, None)])) == ["duplicate"]


def test_a_singles_report_beside_a_row(scene: Scene) -> None:
    pair = scene.players[:2]
    singles_report(pair, S1)
    content = csv_file([a_row(pair, S1), a_row(pair, S2)])

    _error, stored = parity(scene.member, scene.event, content)

    assert results(stored) == ["recorded", "recorded"]


def test_a_disputed_match_refuses_its_scores_and_holds_others(scene: Scene) -> None:
    [match] = scene.sheet([(S1, 1)])
    assert match is not None
    dispute_match(match, actor=scene.players[2].account)

    stored = scene.parity([(S1, 2), (S2, 3), (S3, 1)])

    assert results(stored) == ["duplicate", "recorded", "duplicate"]
    assert held(stored) == [False, True, False]


@pytest.mark.parametrize(
    ("number", "expected"), [(None, "recorded"), (1, "duplicate"), (7, "recorded")]
)
def test_a_score_a_dispute_took_away_comes_back_held(
    scene: Scene, number: int | None, expected: str
) -> None:
    [match] = scene.sheet([(S1, 1)])
    assert match is not None
    dispute_match(match, actor=scene.players[2].account)
    scene.correct(match, S2)

    stored = scene.parity([(S1, number), (S2, None), (S3, 9)])

    assert results(stored) == [expected, "duplicate", "recorded"]
    assert held(stored)[0] == (expected == "recorded")


def test_a_row_is_held_by_a_later_row_of_the_file(scene: Scene) -> None:
    """Only the last row, whose score a dispute took away, holds the one of
    S3: the file lists the stored match too."""
    [match] = scene.sheet([(S1, 1)])
    assert match is not None
    dispute_match(match, actor=scene.players[2].account)
    scene.correct(match, S2)

    listed = scene.parity([(S2, None), (S3, 9), (S1, None)])

    assert results(listed) == ["duplicate", "recorded", "recorded"]
    assert held(listed) == [False, True, True]


def test_an_organizer_in_its_trial(scene: Scene) -> None:
    trial = Scene(trial=True)
    direct_sender().send(trial.players, S1)

    stored = trial.parity([(S2, 1), (S1, 2), (S2, 1), (S3, 3)])

    assert results(stored) == ["recorded", "duplicate", "duplicate", "recorded"]
    assert held(stored) == [True, False, False, True]


# Any mix


CHANGES = (
    *("app", "app", "sheet", "sheet", "report", "report", "confirm", "dispute"),
    *("dispute", "withdraw", "resolve", "correct", "void", "vouch"),
)


class Mix(Scene):
    """A random day of the four players: a few changes, then a file."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)  # noqa: S311 - a repeatable mix, no secret
        super().__init__(
            trial=self.random.random() < 0.15,
            uploader_plays=self.random.random() < 0.25,
        )
        self.lineups: list[list[Player]] = [self.players]
        if self.random.random() < 0.3:
            a, b, c, d = self.players
            self.lineups.append([a, c, b, d])
        self.colleague = member_of(self.event)
        self.other_event = an_event()
        self.other_member = member_of(self.other_event)
        self.apps: list[AppSender] = [
            direct_sender(),
            event_sender(self.event),
            event_sender(self.other_event),
        ]

    def games(self) -> Games:
        return self.random.choice((S1, S1, S2, S2, S3))

    def number(self) -> int | None:
        return self.random.choice((None, None, 1, 2, 3))

    def rows(self, most: int) -> Rows:
        size = self.random.randint(1, most)
        return [(self.games(), self.number()) for _ in range(size)]

    def lineup(self) -> list[Player]:
        return self.random.choice(self.lineups)

    def any_match(self) -> Match | None:
        matches: list[Match | None] = [None, *Match.objects.order_by("pk")]
        return self.random.choice(matches)

    def change(self) -> None:
        """One change of the day. A refused one changes nothing."""
        kind = self.random.choice(CHANGES)
        if kind == "app":
            app, players = self.random.choice(self.apps), self.lineup()
            attempt(lambda: app.send(players, self.games()))
        elif kind == "sheet":
            event, member = self.random.choice(
                (
                    (self.event, self.member),
                    (self.event, self.colleague),
                    (self.other_event, self.other_member),
                )
            )
            ResultsSheet(event, member, self.rows(3)).send_all(self.lineup())
        elif kind == "report":
            players, by = self.lineup(), self.random.randrange(4)
            attempt(lambda: report(players, self.games(), by=by))
        elif (match := self.any_match()) is not None:
            self.change_match(kind, match)

    def change_match(self, kind: str, match: Match) -> None:
        player = self.random.choice(self.players).account
        organizer: dict[str, Any] = {"reason": REASON, "as_organizer": True}
        if kind == "confirm":
            confirm_match(match, actor=player)
        elif kind == "dispute":
            dispute_match(match, actor=player)
        elif kind == "withdraw":
            withdraw_dispute(match, actor=player)
        elif kind == "resolve":
            outcome = self.random.choice(("confirmed", "voided"))
            resolve_dispute(match, actor=self.colleague, outcome=outcome, **organizer)
        elif kind == "correct":
            content = self.content(self.games())
            edit_match(match, actor=self.colleague, **organizer, **content)
        elif kind == "void":
            void_match(match, actor=self.colleague, **organizer)
        else:
            vouch_for_match(match, actor=self.random.choice((player, self.colleague)))

    def file(self) -> bytes:
        return csv_file(
            [
                a_row(
                    self.lineup(),
                    self.games(),
                    self.number(),
                    swapped=self.random.random() < 0.3,
                )
                for _ in range(self.random.randint(2, 6))
            ]
        )


# What a change of the mix may answer when the day does not allow it.
REFUSED = (
    DuplicateMatchError,
    MatchActionDenied,
    MatchPermissionDenied,
    MatchStateError,
    MatchValidationError,
)


def check_mix(seed: int) -> Report:
    mix = Mix(seed)
    for _ in range(mix.random.randint(1, 7)):
        try:
            mix.change()
        except REFUSED:
            continue
    _error, stored = parity(mix.member, mix.event, mix.file())
    return stored


@pytest.mark.parametrize("seed", range(60))
def test_any_day_and_any_file(seed: int) -> None:
    check_mix(seed)


# Reads only


@pytest.fixture
def busy(scene: Scene) -> tuple[Scene, bytes]:
    """A file with a row of every result, a hold it would make, a score a
    dispute took away, and a hold it would end."""
    [disputed] = scene.sheet([(S1, 1)])
    assert disputed is not None
    dispute_match(disputed, actor=scene.players[2].account)
    scene.correct(disputed, S2)
    others = four_players()
    direct_sender().send(others, S1)
    ResultsSheet(scene.event, scene.member, [(S2, 1)]).send_all(others)
    reported = four_players()
    report(reported, S1)
    rows = [
        a_row(scene.players, S1, 5),
        a_row(scene.players, S2, 1),
        a_row(others, S1),
        a_row(reported, S1),
        a_row(reported, ((11, 11),)),
    ]
    return scene, csv_file(rows)


def _preview(scene: Scene, content: bytes) -> Report:
    return preview_results_file(
        account=scene.member,
        event=scene.event,
        content=content,
        game_target=11,
        location="",
    ).report


@pytest.fixture
def signals_sent() -> Iterator[list[str]]:
    sent: list[str] = []
    receivers: list[tuple[Signal, Callable[..., None]]] = []
    for name, signal in {
        "match_confirmed": match_confirmed,
        "match_changed": match_changed,
        "pre_save": pre_save,
        "post_save": post_save,
        "pre_delete": pre_delete,
        "post_delete": post_delete,
    }.items():

        def receiver(*args: Any, _name: str = name, **kwargs: Any) -> None:
            sent.append(_name)

        signal.connect(receiver, weak=False)
        receivers.append((signal, receiver))
    yield sent
    for signal, receiver in receivers:
        signal.disconnect(receiver)


def test_a_preview_writes_nothing_locks_nothing_and_sends_nothing(
    busy: tuple[Scene, bytes],
    signals_sent: list[str],
    django_capture_on_commit_callbacks: Any,
) -> None:
    before = _row_counts()
    signals_sent.clear()

    with (
        mock.patch.object(Task, "apply_async") as apply_async,
        mock.patch.object(Celery, "send_task") as send_task,
        django_capture_on_commit_callbacks() as callbacks,
        CaptureQueriesContext(connection) as queries,
    ):
        found = _preview(*busy)

    assert results(found) == [
        "recorded",
        "duplicate",
        "duplicate",
        "recorded",
        "failed",
    ]
    assert _row_counts() == before
    assert callbacks == []
    assert signals_sent == []
    apply_async.assert_not_called()
    send_task.assert_not_called()
    sql = " ".join(query["sql"] for query in queries.captured_queries).upper()
    for forbidden in (
        *("PG_ADVISORY", "PG_TRY_ADVISORY", "FOR UPDATE", "FOR NO KEY UPDATE"),
        *("FOR SHARE", "FOR KEY SHARE", "INSERT INTO", "UPDATE ", "DELETE FROM"),
    ):
        assert forbidden not in sql


def test_a_preview_runs_in_a_read_only_transaction(
    busy: tuple[Scene, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, content = busy

    def writes(*args: Any, **kwargs: Any) -> Any:
        return SubmissionBatch.objects.create(
            submitted_by_user=scene.member, event=scene.event
        )

    before = SubmissionBatch.objects.count()
    with (
        mock.patch.object(results_files, "check_file_row", writes),
        pytest.raises(DatabaseError, match="read-only transaction"),
    ):
        _preview(scene, content)

    assert SubmissionBatch.objects.count() == before
    # The block rolled back, so the connection may write again.
    writes()


def _queries(scene: Scene, content: bytes) -> int:
    with CaptureQueriesContext(connection) as queries:
        _preview(scene, content)
    return len(queries)


@pytest.mark.parametrize(
    "state",
    [
        *("new", "own_duplicates", "voided", "reported"),
        *("held_beside_another_sender", "a_colleagues_duplicates"),
    ],
)
def test_the_queries_do_not_grow_with_the_rows(scene: Scene, state: str) -> None:
    lineups = [four_players() for _ in range(6)]
    colleague, app = member_of(scene.event), direct_sender()
    for players in lineups:
        if state == "reported":
            report(players, S1)
        elif state == "held_beside_another_sender":
            app.send(players, S2)
        elif state != "new":
            member = colleague if state == "a_colleagues_duplicates" else scene.member
            sheet = ResultsSheet(scene.event, member, [(S1, None)])
            [match] = sheet.send_all(players)
            if state == "voided" and match is not None:
                scene.void(match)
    rows = [a_row(players, S1) for players in lineups]

    found = _preview(scene, csv_file(rows))
    duplicates = state in ("own_duplicates", "a_colleagues_duplicates")
    assert set(results(found)) == {"duplicate" if duplicates else "recorded"}
    assert set(held(found)) == {state == "held_beside_another_sender"}
    assert _queries(scene, csv_file(rows[:2])) == _queries(scene, csv_file(rows))


def test_a_colleagues_match_is_named_to_an_uploader_who_played_in_it() -> None:
    scene = Scene(uploader_plays=True)
    colleague = member_of(scene.event)
    [first] = scene.sheet([(S1, None)], colleague)
    others = four_players()
    ResultsSheet(scene.event, colleague, [(S1, None)]).send_all(others)
    assert first is not None
    rows = [a_row(scene.players, S1), a_row(others, S1)]

    _error, stored = parity(scene.member, scene.event, csv_file(rows))

    assert [row["match"] for row in stored] == [first.public_code, None]


def test_a_row_is_not_compared_with_each_match_once_per_other_match(
    scene: Scene,
) -> None:
    """The work for a lineup's day grows with its matches, not with their
    square, and a hold costs no model instance: 1000 rows beside 1000 stored
    matches make a million holds."""
    scores: list[Games] = [((11, a), (11, b)) for a in range(5) for b in range(4)]
    stored = scene.sheet([(games, None) for games in scores[:10]])
    assert None not in stored
    content = csv_file([a_row(scene.players, games) for games in scores[10:]])
    flags: list[object] = []

    def made(**kwargs: Any) -> None:
        flags.append(kwargs)

    pre_init.connect(made, sender=MatchFlag)
    try:
        with mock.patch.object(_Day, "told", autospec=True) as told:
            found = _preview(scene, content)
    finally:
        pre_init.disconnect(made, sender=MatchFlag)

    assert held(found) == [True] * 10
    assert flags == []
    assert told.call_count == 0


def test_a_path_that_writes_reads_every_fact_itself(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``KnownFacts`` skips reads, so only the preview may pass them."""
    known: list[object] = []

    def spy(**kwargs: Any) -> Any:
        known.append(kwargs.get("known"))
        return draft_match(**kwargs)

    for module in (services, workflow, results_files):
        monkeypatch.setattr(module, "draft_match", spy)

    [match] = scene.sheet([(S1, None)])
    assert match is not None
    scene.correct(match, S2)
    assert known == [None, None]

    _preview(scene, csv_file([a_row(scene.players, S3)]))
    assert known[2] is not None
