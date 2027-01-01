"""A player's insights hold no other player's matches or ratings (#978).

Other players, who joined first, play the same formats on the same days at
the same Event, and have ratings. Every answer stays as it was before they
played. Made-up data only.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_match_update, make_replay

pytestmark = pytest.mark.django_db

INSIGHTS = "/api/v1/me/insights"
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
DAY = date(2026, 6, 1)
# Enough matches for every part of every answer.
MATCHES = 12
PATHS = {
    "get_my_activity": "/activity?start_date=2026-06-01&end_date=2026-06-14",
    "get_my_insights": "/summary?format=doubles",
    "get_my_season_recap": "/recap?year=2026",
    "get_my_month_recap": "/recap/month?year=2026&month=6",
    "get_my_event_recap": "/recap/events/{event}",
    "get_my_milestones": "/milestones",
    "get_my_frequent_opponents": "/opponents",
    "get_my_highlights": "/highlights?format=doubles",
    "get_my_match_map": "/match-map?format=doubles",
}


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.matches.services.timezone.now", lambda: NOW)


@pytest.fixture
def strangers() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def mine(strangers: list[Player]) -> list[Player]:
    """The caller first, then a partner and two opponents."""
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def event() -> Event:
    event: Event = EventFactory.create(start_date=DAY, end_date=DAY + timedelta(20))
    return event


def _play(team: list[Player], event: Event, *, count: int, rating: float) -> None:
    """Doubles matches the first two win, with what the engine stored."""
    replay = make_replay()
    for number in range(count):
        match, _ = saved_match(
            match_format=MatchFormat.DOUBLES,
            players={Team.A: team[:2], Team.B: team[2:]},
            games=((11, 9), (9, 11), (11, 9)),
            played_on=DAY + timedelta(days=number),
            event=event,
        )
        make_match_update(
            match,
            replay,
            {
                **{player: (rating, 80.0) for player in team[:2]},
                **{player: (rating + 0.5, 80.0) for player in team[2:]},
            },
            rating_format=RatingFormat.DOUBLES,
        )


def _rated(player: Player, *, played: int, rating: float) -> None:
    make_history(
        player,
        rating_format=RatingFormat.DOUBLES,
        rating=rating,
        last_played=DAY + timedelta(days=MATCHES - 1),
        matches_played=played,
    )


def _ask(player: Player, path: str) -> dict[str, Any]:
    cache.clear()
    client = Client()
    client.force_login(player.account)
    response = client.get(INSIGHTS + path)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize("operation_id", sorted(PATHS))
def test_other_players_matches_and_ratings_change_nothing(
    operation_id: str, strangers: list[Player], mine: list[Player], event: Event
) -> None:
    path = PATHS[operation_id].format(event=event.public_code)
    _play(mine, event, count=MATCHES, rating=3.5)
    _rated(mine[0], played=MATCHES, rating=3.5)
    before = _ask(mine[0], path)

    _play(strangers, event, count=MATCHES + 2, rating=5.0)
    _rated(strangers[0], played=MATCHES, rating=5.0)

    assert _ask(mine[0], path) == before
    # Theirs is an answer of its own, so there was something to leave out.
    assert _ask(strangers[0], path) != before


@pytest.mark.parametrize("operation_id", ["get_my_season_recap", "get_my_month_recap"])
def test_other_players_matches_do_not_support_my_rating(
    operation_id: str, strangers: list[Player], mine: list[Player], event: Event
) -> None:
    """A rating with more matches than the player has now is left out."""
    path = PATHS[operation_id]
    _play(strangers, event, count=MATCHES, rating=5.0)
    _play(mine, event, count=MATCHES, rating=3.5)
    _rated(mine[0], played=MATCHES + 1, rating=3.5)

    body = _ask(mine[0], path)

    assert body["matches_played"] == MATCHES
    assert body["ratings"] == []
