"""Others see only a live update's change on a player's match list (#702).

Every replay gives each match a change from one consistent calculation.
Shown to others, those changes could be added up to find the match behind a
doubles peak, whose date ADR 0079 withholds, or subtracted to find a hidden
one. So anyone but the player keeps the live update's change from the rating
history, and only the player sees the newest calculation. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate
from apps.ratings.services import (
    LiveUpdateOutcome,
    ReplayOutcome,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.shown import shown_change
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

DAY = date(2026, 3, 1)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def _change(viewer: Player, listed: Player, match: Match, **params: str) -> Any:
    client = Client()
    client.force_login(viewer.account)
    response = client.get(f"/api/v1/players/{listed.public_code}/matches", params)
    assert response.status_code == 200, response.content
    shown = {item["code"]: item["rating_change"] for item in response.json()["items"]}
    return shown[match.public_code]


def _newest(listed: Player, match: Match) -> dict[str, Any]:
    row = MatchUpdate.objects.get(match=match, rating_format=match.format)
    assert row.replay_id is not None
    values = row.players[listed.public_code]
    return {
        # As it is sent: the change of the shown ratings (ADR 0170).
        "delta": shown_change(
            values["rating_before"],
            values["rating_after"],
            delta=None,
            params_version="v2",
        ),
        "provisional": False,
        "demonstration": True,
    }


@pytest.mark.parametrize("match_format", list(MatchFormat))
def test_a_replay_moves_the_change_only_for_the_player(match_format: str) -> None:
    event = EventFactory.create(
        kind=EventKind.TOURNAMENT, organizer=verified_organizer()
    )
    first, players = saved_match(
        match_format=match_format, event=event, played_on=DAY + timedelta(days=10)
    )
    listed = players[Team.A][0]
    stranger = PlayerFactory.create()
    assert first.format in (RatingFormat.SINGLES, RatingFormat.DOUBLES)
    assert update_ratings_for_match(first.pk) == LiveUpdateOutcome.UPDATED
    live = _change(stranger, listed, first)
    assert live is not None
    assert live["provisional"] is True
    late, _ = saved_match(
        match_format=match_format,
        event=event,
        players=players,
        games=((1, 11), (2, 11)),
        played_on=DAY,
    )
    assert update_ratings_for_match(late.pk) == LiveUpdateOutcome.LATE

    assert replay_ratings() == ReplayOutcome.REPLAYED

    # Only the replay rated the late match, and it moved the first one.
    assert _newest(listed, first)["delta"] != live["delta"]
    assert _change(listed, listed, late) == _newest(listed, late)
    assert _change(listed, listed, first) == _newest(listed, first)
    others: list[tuple[Player, dict[str, str]]] = [
        (stranger, {}),
        (players[Team.B][0], {}),
        (listed, {"view_as": "signed_in"}),
    ]
    for viewer, params in others:
        assert _change(viewer, listed, late, **params) is None
        assert _change(viewer, listed, first, **params) == live
