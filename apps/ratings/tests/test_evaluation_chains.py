"""The chain counts of the evaluation export (#789). Made-up data only.

Every state comes from the real services, so a changed void cause or Audit
Event shows here.
"""

import json
from collections.abc import Callable, Collection
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.events.models import Event
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    an_event,
    confirm_report,
    event_sender,
    four_players,
    report,
)
from apps.matches.tests.void_dispute_builders import (
    REASON,
    event_match,
    member_of,
    organizer_void,
)
from apps.matches.workflow import (
    dispute_match,
    dispute_void,
    edit_match,
    expire_disputes_and_holds,
    expire_unconfirmed_matches,
    resolve_dispute,
    void_match,
    void_submitter_matches,
    withdraw_dispute,
)
from apps.partners.approval import revoke_application
from apps.partners.tests.factories import reviewer
from apps.players.models import Player
from apps.ratings.evaluation_chains import (
    ChainCounts,
    Window,
    count_window_chains,
    window_counts_json,
)

pytestmark = pytest.mark.django_db

DAY = WORKFLOW_PLAYED_ON
WINDOW = Window(DAY, DAY)
NOTHING = ChainCounts(unconfirmed={}, corrected=0, disputed={}, withheld={}, overdue=0)


@pytest.fixture(autouse=True)
def _default_periods(settings: Settings) -> None:
    settings.MATCH_CONFIRMATION_EXPIRY_DAYS = 30
    settings.MATCH_DISPUTE_EXPIRY_DAYS = 30
    settings.MATCH_DUPLICATE_HOLD_DAYS = 14


@pytest.fixture
def players() -> list[Player]:
    return four_players()


@pytest.fixture
def event() -> Event:
    return an_event()


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


@pytest.fixture
def moderator() -> User:
    account: User = UserFactory.create(mfa=True)
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="matches", codename="moderate_match"
        )
    )
    return account


def _in_days(days: int) -> datetime:
    return timezone.now() + timedelta(days=days)


def _count(
    window: Window = WINDOW,
    *,
    now: datetime | None = None,
    removed: Collection[int] = (),
) -> ChainCounts:
    return count_window_chains(
        window, now=now or timezone.now(), removed_accounts=removed
    )


def _confirmed(players: list[Player], games: tuple[tuple[int, int], ...] = S1) -> Match:
    return confirm_report(report(players, games), players)


def _correct(match: Match, players: list[Player], actor: Any, **fields: Any) -> Match:
    content: dict[str, Any] = {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": S3,
        "played_on": DAY,
    }
    return edit_match(match, actor=actor, **(content | fields))


def _withheld(state: str, chains: int = 1, *, disputed: bool = False) -> ChainCounts:
    return ChainCounts(
        unconfirmed={},
        corrected=0,
        disputed={state: chains} if disputed else {},
        withheld={state: chains},
        overdue=0,
    )


def _unconfirmed(
    state: str, via: str = "user", *, has_event: bool = False, disputed: bool = False
) -> ChainCounts:
    return ChainCounts(
        unconfirmed={(state, via, has_event): 1},
        corrected=0,
        disputed={state: 1} if disputed else {},
        withheld={},
        overdue=0,
    )


# Which summary a chain is in


def test_a_counted_match_is_in_no_count(players: list[Player]) -> None:
    _confirmed(players)

    assert _count() == NOTHING


def test_a_pending_report_is_unconfirmed(players: list[Player]) -> None:
    report(players)

    assert _count() == _unconfirmed("pending")


def test_a_match_disputed_before_anyone_confirmed_it_is_unconfirmed(
    players: list[Player],
) -> None:
    dispute_match(report(players), actor=players[2].account)

    assert _count() == _unconfirmed("disputed", disputed=True)


def test_a_disputed_match_that_was_confirmed_is_withheld(
    players: list[Player],
) -> None:
    dispute_match(_confirmed(players), actor=players[2].account)

    assert _count() == _withheld("disputed", disputed=True)


def test_the_route_and_the_event_are_those_of_the_first_match(
    event: Event, players: list[Player], member: User
) -> None:
    trial = an_event(trial=True)
    event_sender(trial).send(players)

    assert _count() == _unconfirmed("pending", "app", has_event=True)


def test_two_matches_that_hold_each_other_are_both_held(
    players: list[Player],
) -> None:
    _confirmed(players, S1)
    _confirmed(players, S2)

    assert _count() == _withheld("held_duplicate", 2)


def test_a_hold_comes_before_the_status(players: list[Player]) -> None:
    _confirmed(players, S1)
    dispute_match(report(players, S2), actor=players[2].account)

    counts = _count()

    assert counts.withheld == {"held_duplicate": 1}
    assert counts.unconfirmed == {("held_duplicate", "user", False): 1}
    assert counts.disputed == {"held_duplicate": 1}


# The causes of a void


def test_the_expiry_of_an_unconfirmed_match(players: list[Player]) -> None:
    report(players)
    expire_unconfirmed_matches(now=_in_days(31))

    assert _count() == _unconfirmed("voided_other")


def test_the_expiry_of_a_dispute(players: list[Player]) -> None:
    dispute_match(_confirmed(players), actor=players[2].account)
    expire_disputes_and_holds(now=_in_days(31))

    assert _count() == _withheld("dispute_expired", disputed=True)


def test_the_end_of_a_hold(players: list[Player]) -> None:
    _confirmed(players, S1)
    _confirmed(players, S2)
    expire_disputes_and_holds(now=_in_days(15))

    assert _count() == _withheld("duplicate_voided")


def test_a_void_by_the_organizer(
    event: Event, players: list[Player], member: User
) -> None:
    organizer_void(event_match(event, players, member), member)

    assert _count() == _withheld("organizer_voided")


def test_a_void_by_a_member_without_the_organizers_operation(
    event: Event, players: list[Player], member: User
) -> None:
    void_match(event_match(event, players, member), actor=member)

    assert _count() == _withheld("organizer_voided")


def test_a_void_by_the_application_that_sent_it(
    event: Event, players: list[Player]
) -> None:
    sender = event_sender(event)
    void_match(sender.send(players), actor=sender.application)

    assert _count() == _withheld("organizer_voided")


def test_a_dispute_the_organizer_settled_as_void(
    event: Event, players: list[Player], member: User
) -> None:
    match = dispute_match(event_match(event, players, member), actor=players[0].account)
    resolve_dispute(match, actor=member, outcome=MatchStatus.VOIDED, reason=REASON)

    assert _count() == _withheld("organizer_voided", disputed=True)


def test_a_moderators_bulk_void(
    event: Event, players: list[Player], member: User, moderator: User
) -> None:
    event_match(event, players, member)
    result = void_submitter_matches(
        member,
        recorded_since=timezone.now().date() - timedelta(days=1),
        actor=moderator,
        reason=REASON,
    )
    assert result.voided == 1

    assert _count() == _withheld("moderator_voided")


def test_the_void_on_a_revocation(
    players: list[Player], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    application = direct_application()
    record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=S1,
        played_on=DAY,
        submitted_by_application=application,
        external_id="made-up-1",
        match_type="tournament",
    )
    with django_capture_on_commit_callbacks(execute=True):
        revoke_application(application, actor=reviewer(), reason=REASON)

    assert _count() == _unconfirmed("moderator_voided", "app")


def test_a_dispute_of_a_void_is_neither_a_dispute_nor_a_new_cause(
    event: Event, players: list[Player], member: User
) -> None:
    match = organizer_void(event_match(event, players, member), member)
    dispute_void(match, actor=players[0].account)

    assert _count() == _withheld("organizer_voided")

    expire_disputes_and_holds(now=_in_days(31))

    assert _count() == _withheld("organizer_voided")


# Chains


def test_a_counted_correction_is_one_corrected_chain(
    event: Event, players: list[Player], member: User
) -> None:
    match = event_match(event, players, member)
    second = _correct(match, players, member)
    _correct(second, players, member, games=S2)

    assert _count() == ChainCounts(
        unconfirmed={}, corrected=1, disputed={}, withheld={}, overdue=0
    )


def test_a_chain_takes_the_state_of_its_last_match(
    event: Event, players: list[Player], member: User
) -> None:
    match = event_match(event, players, member)
    organizer_void(_correct(match, players, member), member)

    assert _count() == _withheld("organizer_voided")


def test_a_pending_correction_of_a_confirmed_match_is_withheld(
    players: list[Player],
) -> None:
    match = dispute_match(_confirmed(players), actor=players[2].account)
    corrected = _correct(match, players, players[2].account, as_player=True)
    assert corrected.status == MatchStatus.PENDING

    assert _count() == _withheld("pending", disputed=True)


def test_a_dispute_on_an_earlier_match_counts_also_when_withdrawn(
    event: Event, players: list[Player], member: User
) -> None:
    match = dispute_match(event_match(event, players, member), actor=players[0].account)
    withdraw_dispute(match, actor=players[0].account)
    assert _count() == NOTHING
    corrected = _correct(match, players, member)
    assert _count() == ChainCounts(
        unconfirmed={}, corrected=1, disputed={}, withheld={}, overdue=0
    )
    organizer_void(corrected, member)

    assert _count() == _withheld("organizer_voided", disputed=True)


def test_a_chain_is_in_every_window_that_one_of_its_matches_is_dated_in(
    event: Event, players: list[Player], member: User
) -> None:
    match = event_match(event, players, member)
    later = DAY + timedelta(days=10)
    corrected = _correct(match, players, member, played_on=later)
    organizer_void(corrected, member)

    expected = _withheld("organizer_voided")
    assert _count(Window(DAY, DAY)) == expected
    assert _count(Window(later, later)) == expected
    assert _count(Window(DAY, later)) == expected
    assert _count(Window(DAY + timedelta(days=1), later - timedelta(days=1))) == NOTHING
    assert _count(Window(date(2025, 1, 1), DAY - timedelta(days=1))) == NOTHING


@pytest.mark.parametrize("in_first", [True, False])
def test_a_chain_that_a_removed_child_played_any_match_of_is_left_out(
    in_first: bool, event: Event, players: list[Player], member: User
) -> None:
    other = four_players()[0]
    match = event_match(event, players, member)
    corrected = _correct(match, players, member, team_a=[players[0], other])
    organizer_void(corrected, member)
    child = players[1] if in_first else other

    assert _count(removed={child.account_id}) == NOTHING
    assert _count() == _withheld("organizer_voided")


# Matches the daily job has not settled yet


def test_the_overdue_matches_are_those_the_job_then_voids(
    players: list[Player],
) -> None:
    dispute_match(_confirmed(players), actor=players[0].account)
    others = four_players()
    _confirmed(others, S1)
    _confirmed(others, S2)
    now = _in_days(31)

    counts = _count(now=now)

    assert counts.overdue == 2
    assert _count(now=_in_days(1)).overdue == 0
    assert _count(
        Window(DAY + timedelta(days=1), DAY + timedelta(days=2)), now=now
    ) == (NOTHING)
    assert _count(now=now, removed={players[3].account_id}).overdue == 1
    voided = Match.objects.filter(status=MatchStatus.VOIDED)
    assert voided.count() == 0
    expire_disputes_and_holds(now=now)
    assert voided.count() == counts.overdue
    assert _count(now=now).overdue == 0


# The queries and the file


def test_the_number_of_queries_does_not_grow_with_the_matches(
    event: Event, member: User
) -> None:
    def add() -> None:
        organizer_void(event_match(event, four_players(), member), member)
        report(four_players())

    add()
    _count()  # Content types are read once.
    with CaptureQueriesContext(connection) as few:
        _count()
    for _ in range(3):
        add()
    with CaptureQueriesContext(connection) as many:
        counts = _count()

    assert len(many) == len(few)
    assert counts.withheld == {"organizer_voided": 4}


def test_the_file_has_exactly_the_fields_of_format_1() -> None:
    counts = ChainCounts(
        unconfirmed={
            ("voided_other", "user", False): 2,
            ("pending", "app", True): 1,
            ("pending", "user", True): 3,
        },
        corrected=4,
        disputed={"disputed": 1},
        withheld={"organizer_voided": 5, "disputed": 1},
        overdue=6,
    )

    text = window_counts_json(
        counts,
        window=Window(date(2027, 3, 9), date(2027, 4, 10)),
        exported_at=datetime(2027, 5, 12, 12, 0, 1, tzinfo=UTC),
        matches_sha256="a" * 64,
        expiry_runs=[
            datetime(2027, 5, 12, 3, 30, tzinfo=UTC),
            datetime(2027, 5, 11, 3, 30, tzinfo=UTC),
        ],
    )

    assert text.endswith("}\n")
    data = json.loads(text)
    assert data == {
        "format": 1,
        "exported_at": "2027-05-12T12:00:01+00:00",
        "matches_sha256": "a" * 64,
        "withheld_sha256": None,
        "window_start": "2027-03-09",
        "stopping_date": "2027-04-10",
        "unconfirmed_window_matches": [
            {
                "state": "pending",
                "submitted_via": "app",
                "has_event": True,
                "chains": 1,
            },
            {
                "state": "pending",
                "submitted_via": "user",
                "has_event": True,
                "chains": 3,
            },
            {
                "state": "voided_other",
                "submitted_via": "user",
                "has_event": False,
                "chains": 2,
            },
        ],
        "corrected_window_chains": 4,
        "disputed_window_chains": [{"state": "disputed", "chains": 1}],
        "withheld_window_chains": [
            {"state": "disputed", "chains": 1},
            {"state": "organizer_voided", "chains": 5},
        ],
        "expiry_runs": ["2027-05-11T03:30:00+00:00", "2027-05-12T03:30:00+00:00"],
        "overdue_window_matches": 6,
    }
    assert list(data)[:3] == ["format", "exported_at", "matches_sha256"]


def test_empty_lists_are_written() -> None:
    data = json.loads(
        window_counts_json(
            NOTHING,
            window=WINDOW,
            exported_at=datetime(2027, 5, 12, 12, tzinfo=UTC),
            matches_sha256="a" * 64,
            expiry_runs=[],
        )
    )

    assert data["withheld_window_chains"] == []
    assert data["unconfirmed_window_matches"] == []
    assert data["disputed_window_chains"] == []
    assert data["expiry_runs"] == []
