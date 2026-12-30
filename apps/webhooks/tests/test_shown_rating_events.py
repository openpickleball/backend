"""A rating event sends shown ratings (#863, ADR 0170).

The old and the new rating each go by their own stored set, and an event is
written only when a value it shows changed. Real rating services, made-up
data only.
"""

from datetime import date
from typing import Any

import open_engine
import pytest

from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.services import _remove_rating, record_replay
from apps.ratings.tests.factories import replay_provenance
from apps.ratings.tests.notices import replayed
from apps.webhooks.models import WebhookEvent
from apps.webhooks.payloads import PAYLOAD_VERSION
from apps.webhooks.tests.builders import endpoint_for, link_player

pytestmark = pytest.mark.django_db


@pytest.fixture
def player() -> Player:
    """A player linked to an application that wants every event."""
    application = approved_application()
    made: Player = PlayerFactory.create()
    endpoint_for(application)
    link_player(application, made)
    return made


def _rate(
    player: Player, rating: float, params_version: str, day: int, **summary: Any
) -> None:
    replayed(
        player,
        rating,
        matches_played=3,
        provenance={"params_version": params_version, "as_of": date(2026, 4, day)},
        **summary,
    )


def _sent() -> list[tuple[float | None, float | None]]:
    """The old and new rating of every event, and forget them."""
    payloads = [event.payload for event in WebhookEvent.objects.order_by("pk")]
    WebhookEvent.objects.all().delete()
    assert {payload["version"] for payload in payloads} <= {PAYLOAD_VERSION}
    return [(one["data"]["old_rating"], one["data"]["rating"]) for one in payloads]


def test_both_ratings_are_shown_each_by_its_own_set(player: Player) -> None:
    shown = open_engine.shown_rating
    _rate(player, 2.3, "v1", 1)
    _rate(player, 1.4, "v2", 2)
    _rate(player, 1.1, "v2", 3)
    assert _sent() == [
        (None, 2.3),
        (2.3, shown(1.4)),
        (shown(1.4), shown(1.1)),
    ]


def test_a_removed_rating_sends_its_shown_old_value(player: Player) -> None:
    _rate(player, 1.4, "v2", 1)
    _sent()
    replay = record_replay(replay_provenance(params_version="v2"))
    _remove_rating(player=player, state=RatingState.objects.get(), replay=replay)
    assert _sent() == [(open_engine.shown_rating(1.4), None)]


def test_a_change_that_is_not_seen_sends_nothing(player: Player) -> None:
    """The same real number of another set is sent as another one, and two
    very low numbers as the same one."""
    _rate(player, 2.3, "v1", 1)
    _rate(player, 2.3, "v2", 2)
    assert _sent() == [(None, 2.3), (2.3, open_engine.shown_rating(2.3))]

    assert open_engine.shown_rating(-40.0) == open_engine.shown_rating(-41.0) == 2.0
    _rate(player, -40.0, "v2", 3)
    _sent()
    _rate(player, -41.0, "v2", 4)
    assert _sent() == []
