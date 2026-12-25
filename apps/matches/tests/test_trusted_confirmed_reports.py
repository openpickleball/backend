"""A player's report that a trusted submitter confirmed (#647, ADR 0024).

An Event submitter's or a direct application's exact duplicate confirms a
player's pending self-reported match, but the engine rates a self-reported
match only once a player on each team confirmed it. Until then the team
that has not confirmed finds the match waiting on them (needs-you and the
awaiting confirmation list), and the confirmation that completes both
teams queues the live rating update. Made-up data only.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import (
    MyMatchState,
    awaiting_confirmation,
    confirm_match,
    my_matches,
    viewer_state,
)
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.ratings import tasks

pytestmark = pytest.mark.django_db

LIST = "/api/v1/me/matches"
AWAITING = "/api/v1/me/matches/awaiting-confirmation"

Capture = Callable[..., AbstractContextManager[list[Callable[[], None]]]]


def _content(players: list[Player]) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": WORKFLOW_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
    }


def _event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


def _member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _duplicate(kind: str, players: list[Player]) -> Match:
    """The trusted submitter's exact duplicate of the players' report."""
    match kind:
        case "event_member":
            event = _event()
            submitter: dict[str, Any] = {
                "submitted_by_user": _member(event),
                "event": event,
            }
        case "event_app":
            event = _event()
            application = approved_application(organizer=event.organizer)
            submitter = {"submitted_by_application": application, "event": event}
        case _:
            submitter = {
                "submitted_by_application": direct_application(trial=False),
                "match_type": MatchType.LEAGUE,
            }
    recorded = record_match(**submitter, **_content(players))
    assert not recorded.created
    return recorded.match


@pytest.fixture(params=["event_member", "event_app", "direct"])
def report(request: pytest.FixtureRequest, players: list[Player]) -> Match:
    """Players 0 and 1 reported it and confirmed it for their team; a
    trusted submitter's duplicate then confirmed it. Players 2 and 3 have
    not confirmed it."""
    reported = record_match(
        submitted_by_user=players[0].account, **_content(players)
    ).match
    confirm_match(reported, actor=players[0].account)
    duplicate = _duplicate(request.param, players)
    assert duplicate.pk == reported.pk
    reported.refresh_from_db()
    assert reported.status == MatchStatus.CONFIRMED
    assert reported.match_type == MatchType.SELF_REPORTED
    return reported


def _state(match: Match, player: Player) -> str:
    state: str = (
        Match.objects.filter(pk=match.pk)
        .annotate(state=viewer_state(player))
        .values_list("state", flat=True)
        .get()
    )
    return state


def _needs(player: Player) -> set[int]:
    return set(
        my_matches(player, {MyMatchState.NEEDS_YOU}).values_list("pk", flat=True)
    )


def _awaiting(player: Player) -> set[int]:
    return set(awaiting_confirmation(player).values_list("pk", flat=True))


# Criterion 2: the other team finds it waiting on them.


def test_the_other_team_finds_it_waiting_on_them(
    report: Match, players: list[Player]
) -> None:
    for player in players[2:]:
        assert _awaiting(player) == {report.pk}
        assert _needs(player) == {report.pk}
        assert _state(report, player) == MyMatchState.NEEDS_YOU


def test_the_reporting_team_sees_it_confirmed(
    report: Match, players: list[Player]
) -> None:
    for player in players[:2]:
        assert _awaiting(player) == set()
        assert _needs(player) == set()
        assert _state(report, player) == MyMatchState.CONFIRMED


def test_it_leaves_the_lists_once_the_other_team_confirms(
    report: Match, players: list[Player]
) -> None:
    confirm_match(report, actor=players[3].account)

    for player in players:
        assert _awaiting(player) == set()
        assert _needs(player) == set()
        assert _state(report, player) == MyMatchState.CONFIRMED


def test_a_confirmed_event_match_waits_on_no_one(players: list[Player]) -> None:
    # Created confirmed by its Event's submitter: not self-reported, so
    # the engine needs no player's confirmation.
    event = _event()
    match = record_match(
        submitted_by_user=_member(event), event=event, **_content(players)
    ).match
    assert match.status == MatchStatus.CONFIRMED

    for player in players:
        assert _awaiting(player) == set()
        assert _state(match, player) == MyMatchState.CONFIRMED


def _signed_in(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _listed(client: Client, url: str) -> dict[str, str | None]:
    response = client.get(url)
    assert response.status_code == 200, response.content
    return {item["code"]: item.get("viewer_state") for item in response.json()["items"]}


def test_the_api_lists_it_for_the_other_team_until_they_confirm(
    report: Match, players: list[Player]
) -> None:
    other = _signed_in(players[2].account)
    reporter = _signed_in(players[1].account)
    code = report.public_code

    assert _listed(other, f"{LIST}?show=needs-you") == {code: "needs-you"}
    assert code in _listed(other, AWAITING)
    assert _listed(reporter, f"{LIST}?show=needs-you") == {}
    assert _listed(reporter, AWAITING) == {}

    response = other.post(f"/api/v1/matches/{code}/confirm")

    assert response.status_code == 200, response.content
    assert _listed(other, f"{LIST}?show=needs-you") == {}
    assert _listed(other, AWAITING) == {}
    assert _listed(other, f"{LIST}?show=confirmed") == {code: "confirmed"}


# Criterion 3: the confirmation that completes both teams queues the live
# rating update, once.


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    monkeypatch.setattr(tasks.update_ratings_for_match, "delay", calls.append)
    return calls


def test_the_completing_confirmation_queues_the_rating_update(
    report: Match,
    players: list[Player],
    queued: list[int],
    signals: SignalLog,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(report, actor=players[2].account)

    assert queued == [report.pk]
    # The status did not change, so no match_confirmed (and no
    # match.confirmed webhook event).
    assert signals.confirmed == []


def test_a_repeat_or_a_second_confirmation_queues_nothing(
    report: Match,
    players: list[Player],
    queued: list[int],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(report, actor=players[2].account)
    queued.clear()

    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(report, actor=players[2].account)
        confirm_match(report, actor=players[3].account)

    assert queued == []


def test_a_confirmation_from_the_reporting_team_queues_nothing(
    report: Match,
    players: list[Player],
    queued: list[int],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(report, actor=players[1].account)

    assert queued == []
    assert _needs(players[2]) == {report.pk}


def test_confirming_a_confirmed_event_match_queues_nothing(
    players: list[Player],
    queued: list[int],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    event = _event()
    match = record_match(
        submitted_by_user=_member(event), event=event, **_content(players)
    ).match
    queued.clear()

    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(match, actor=players[0].account)
        confirm_match(match, actor=players[2].account)

    assert queued == []
