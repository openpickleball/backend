"""Ratings after a void dispute is settled (#586, ADR 0131).

A restored match counts again: the ratings equal a full replay of the same
ledger, and the ratings from before the void. No other step of a void
dispute asks for rating work. Made-up data only.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches.models import Match
from apps.matches.tests.void_dispute_builders import (
    REASON,
    age_disputes,
    event_match,
    member_of,
    organizer_void,
)
from apps.matches.workflow import (
    correct_voided_match,
    dispute_void,
    expire_disputes_and_holds,
    restore_voided_match,
    uphold_void,
    withdraw_void_dispute,
)
from apps.players.models import Player
from apps.ratings.models import RatingReplayRequest, RatingState, ReplayReason
from apps.ratings.services import SUMMARY_FIELDS, ReplayOutcome, replay_ratings

pytestmark = pytest.mark.django_db

type Capture = Callable[..., AbstractContextManager[list[Callable[[], None]]]]
type Ratings = dict[tuple[int, str], dict[str, Any]]

LATER = date(2026, 6, 3)


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


def _ratings() -> Ratings:
    return {
        (state.player_id, state.rating_format): {
            name: getattr(state, name) for name in SUMMARY_FIELDS
        }
        for state in RatingState.objects.all()
    }


def _full_replay() -> Ratings:
    RatingReplayRequest.objects.create(
        earliest_date=date(2026, 6, 1), reason=ReplayReason.REPLAY_NEEDED
    )
    assert replay_ratings() == ReplayOutcome.REPLAYED
    return _ratings()


@pytest.fixture
def disputed(
    event: Event,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> Match:
    """A rated match the Organizer voided, with a later match still counted."""
    with django_capture_on_commit_callbacks(execute=True):
        match = event_match(event, players, member)
    with django_capture_on_commit_callbacks(execute=True):
        event_match(
            event,
            [players[0], players[2], players[1], players[3]],
            member,
            played_on=LATER,
            games=((11, 2), (11, 8)),
        )
    with django_capture_on_commit_callbacks(execute=True):
        organizer_void(match, member)
    with django_capture_on_commit_callbacks(execute=True):
        dispute_void(match, actor=players[0].account)
    return match


def test_a_restored_match_gives_the_ratings_from_before_the_void(
    event: Event,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = event_match(event, players, member)
    event_match(
        event,
        [players[0], players[2], players[1], players[3]],
        member,
        played_on=LATER,
        games=((11, 2), (11, 8)),
    )
    before = _full_replay()
    with django_capture_on_commit_callbacks(execute=True):
        organizer_void(match, member)
    while_voided = _ratings()
    assert while_voided != before
    dispute_void(match, actor=players[0].account)

    with django_capture_on_commit_callbacks(execute=True):
        restore_voided_match(match, actor=member, reason=REASON)

    restored = _ratings()
    assert restored == before
    assert restored == _full_replay()


def test_a_corrected_match_gives_the_ratings_of_a_full_replay(
    disputed: Match,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    while_voided = _ratings()

    with django_capture_on_commit_callbacks(execute=True):
        correct_voided_match(
            disputed,
            actor=member,
            reason=REASON,
            format="doubles",
            team_a=players[2:],
            team_b=players[:2],
            games=((11, 1), (11, 2)),
            played_on=disputed.played_on,
        )

    corrected = _ratings()
    assert corrected != while_voided
    assert corrected == _full_replay()


def _uphold(match: Match, players: list[Player], member: User) -> None:
    uphold_void(match, actor=member, reason=REASON)


def _withdraw(match: Match, players: list[Player], member: User) -> None:
    withdraw_void_dispute(match, actor=players[0].account)


def _join(match: Match, players: list[Player], member: User) -> None:
    dispute_void(match, actor=players[1].account)


def _expire(match: Match, players: list[Player], member: User) -> None:
    age_disputes(match, datetime.now(UTC) - timedelta(days=400))
    assert expire_disputes_and_holds() == 1


@pytest.mark.parametrize("step", [_uphold, _withdraw, _join, _expire])
def test_no_other_step_asks_for_rating_work(
    disputed: Match,
    players: list[Player],
    member: User,
    django_capture_on_commit_callbacks: Capture,
    monkeypatch: pytest.MonkeyPatch,
    step: Callable[[Match, list[Player], User], None],
) -> None:
    queued: list[str] = []
    for task in ("update_ratings_for_match", "replay_ratings"):
        monkeypatch.setattr(
            f"apps.ratings.tasks.{task}.apply_async",
            lambda *args, _task=task, **kwargs: queued.append(_task),
        )
    requests = RatingReplayRequest.objects.count()
    before = _ratings()

    with django_capture_on_commit_callbacks(execute=True):
        step(disputed, players, member)

    assert queued == []
    assert RatingReplayRequest.objects.count() == requests
    assert _ratings() == before
