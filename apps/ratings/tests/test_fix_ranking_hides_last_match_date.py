"""A ranking entry never says when the player last played (#567).

ADR 0074 decision 7 keeps ``last_played`` and any update time out of a
ranking entry. A reliability path assumes its matches are played on the
date the rating was measured at, which after a live update is the date of
the player's last match, so an entry has no path. Made-up data only.
"""

from collections.abc import Iterator
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.services import (
    LiveUpdateOutcome,
    recompute_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import PLAYED_ON, saved_match

pytestmark = pytest.mark.django_db

REPLAYED_ON = PLAYED_ON + timedelta(days=40)
LAST_PLAYED = PLAYED_ON + timedelta(days=45)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _singles(player: Player, day: int) -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=PLAYED_ON + timedelta(days=day),
    )
    return match


def test_an_entry_does_not_show_the_date_of_the_last_match() -> None:
    player: Player = PlayerFactory.create()
    for day in range(15):
        _singles(player, day)
    recompute_ratings(as_of=REPLAYED_ON)
    last = _singles(player, 45)
    assert update_ratings_for_match(last.pk) == LiveUpdateOutcome.UPDATED
    state = RatingState.objects.get(player=player, rating_format="singles")
    assert (state.established, state.last_played) == (True, LAST_PLAYED)
    client = Client()
    client.force_login(UserFactory.create())

    response = client.get("/api/v1/rankings", {"rating_format": "singles"})

    assert response.status_code == 200
    (entry,) = response.json()["entries"]
    assert entry["code"] == player.public_code
    assert "reliability_path" not in entry
    assert LAST_PLAYED.isoformat() not in response.content.decode()
