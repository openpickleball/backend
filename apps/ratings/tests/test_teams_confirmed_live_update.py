"""The live rating update for a report a trusted submitter confirmed (#647).

An Event submitter's or a direct application's exact duplicate confirms a
player's pending self-reported match, but the engine refuses it until a
player on each team confirmed it, so that live update is rejected. The
participant confirmation that completes both teams queues the update
again, and this time it rates the match. Made-up data only.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date
from typing import Any

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.services import record_match
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import confirm_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import engine_adapter, services, tasks
from apps.ratings.models import (
    EngineSnapshot,
    RatingHistory,
    RatingReplayRequest,
    RatingState,
    ReplayReason,
)

pytestmark = pytest.mark.django_db

Capture = Callable[..., AbstractContextManager[list[Callable[[], None]]]]


def _content(players: list[Player]) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": ((11, 7), (9, 11), (11, 4)),
        "played_on": date(2026, 6, 1),
    }


def _trusted(kind: str) -> dict[str, Any]:
    if kind == "event":
        event = EventFactory.create(organizer=verified_organizer())
        account: User = UserFactory.create()
        OrganizerMemberFactory.create(organizer=event.organizer, account=account)
        return {"submitted_by_user": account, "event": event}
    return {
        "submitted_by_application": direct_application(trial=False),
        "match_type": MatchType.LEAGUE,
    }


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture(params=["event", "direct"])
def report(
    request: pytest.FixtureRequest,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> Match:
    """Reported and confirmed by team A, then confirmed by a trusted
    submitter's duplicate, with each live update run."""
    with django_capture_on_commit_callbacks(execute=True):
        reported = record_match(
            submitted_by_user=players[0].account, **_content(players)
        ).match
        confirm_match(reported, actor=players[0].account)
    with django_capture_on_commit_callbacks(execute=True):
        recorded = record_match(**_trusted(request.param), **_content(players))
    assert recorded.match.pk == reported.pk
    reported.refresh_from_db()
    assert reported.status == MatchStatus.CONFIRMED
    assert reported.match_type == MatchType.SELF_REPORTED
    # The engine refused it: only team A confirmed it.
    assert not RatingHistory.objects.filter(match=reported).exists()
    return reported


def test_the_completing_confirmation_rates_the_match(
    report: Match, players: list[Player], django_capture_on_commit_callbacks: Capture
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(report, actor=players[2].account)

    rated = set(
        RatingHistory.objects.filter(match=report).values_list("player_id", flat=True)
    )
    assert rated == {player.pk for player in players}


def test_the_queued_update_reports_updated(
    report: Match,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued: list[int] = []
    monkeypatch.setattr(tasks.update_ratings_for_match, "delay", queued.append)

    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(report, actor=players[3].account)

    assert queued == [report.pk]
    assert services.update_ratings_for_match(report.pk) == (
        services.LiveUpdateOutcome.UPDATED
    )


def test_a_replay_before_the_completing_confirmation_hands_it_to_a_replay(
    report: Match,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A full replay while only team A confirmed: the engine considers the
    # match, refuses it, and reserves its id in the stored snapshot.
    with django_capture_on_commit_callbacks(execute=False):
        services.request_replay(report.played_on, ReplayReason.SCHEDULED)
    assert services.replay_ratings() == services.ReplayOutcome.REPLAYED
    queued: list[int] = []
    monkeypatch.setattr(tasks.update_ratings_for_match, "delay", queued.append)
    monkeypatch.setattr(tasks.replay_ratings, "apply_async", lambda **kwargs: None)

    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(report, actor=players[2].account)
    assert queued == [report.pk]

    # The live update cannot record a reserved id: only a replay can.
    with django_capture_on_commit_callbacks(execute=False):
        outcome = services.update_ratings_for_match(report.pk)
    assert outcome == services.LiveUpdateOutcome.REPLAY_NEEDED
    assert RatingReplayRequest.objects.exists()

    assert services.replay_ratings() == services.ReplayOutcome.REPLAYED
    # No player had a rating before: the replay rated the match.
    [row] = EngineSnapshot.objects.all()
    assert engine_adapter.snapshot_holds_match(row.snapshot, report)
    rated = set(
        RatingState.objects.filter(rating_format=report.rating_format).values_list(
            "player_id", flat=True
        )
    )
    assert rated == {player.pk for player in players}
