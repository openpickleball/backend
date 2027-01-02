"""The data export holds shown ratings, never the real ones (#863, ADR 0170).

The current rating, the history, and the player's own ``rating.change`` Audit
Events. The rating deviation and everything else stay as stored. Made-up data
only.
"""

import json
from collections.abc import Iterator
from datetime import date
from typing import Any

import open_engine
import pytest

from apps.audit.models import AuditAction, AuditEvent
from apps.exports.builder import build_export
from apps.matches.models import MatchFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.services import apply_rating
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import rating_summary
from apps.ratings.tests.notices import replayed

pytestmark = pytest.mark.django_db

SHOWN = open_engine.shown_rating


def _export(player: Player) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(build_export(player.account).model_dump_json())
    return body


@pytest.fixture
def player() -> Player:
    """Rated 2.3 by set v1, 1.8 by a replay of v2, and 1.83 by a match."""
    made: Player = PlayerFactory.create()
    for rating, params_version, day in ((2.3, "v1", 1), (1.8, "v2", 2)):
        replayed(
            made,
            rating,
            matches_played=3,
            rating_format="singles",
            provenance={"params_version": params_version, "as_of": date(2026, 4, day)},
        )
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [made], Team.B: [PlayerFactory.create()]},
    )
    apply_rating(
        player=made,
        summary=rating_summary(
            made, rating=1.83, rating_format="singles", params_version="v2"
        ),
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        delta=0.03,
    )
    return made


def test_the_rating_and_its_history_are_shown(player: Player) -> None:
    body = _export(player)
    assert body["ratings"]["singles"]["rating"] == SHOWN(1.83)
    assert body["ratings"]["singles"]["rd"] == 0.4123
    assert [(row["rating"], row["delta"]) for row in body["rating_history"]] == [
        (2.3, None),
        (SHOWN(1.8), None),
        (SHOWN(1.83), 0.01),
    ]


def test_the_players_own_audit_events_are_shown(player: Player) -> None:
    events = [
        event
        for event in _export(player)["audit_events"]
        if event["action"] == "rating.change"
    ]
    assert [
        (event["before"] and event["before"]["rating"], event["after"]["rating"])
        for event in events
    ] == [(None, 2.3), (2.3, SHOWN(1.8)), (SHOWN(1.8), SHOWN(1.83))]
    # Only that number is another one than the stored event's.
    stored = AuditEvent.objects.filter(action=AuditAction.RATING_CHANGE)
    for event, row in zip(events, stored.order_by("pk"), strict=True):
        assert row.after is not None
        assert row.after["rating"] in (2.3, 1.8, 1.83)
        assert event["after"] == {
            key: value
            for key, value in (row.after | {"rating": event["after"]["rating"]}).items()
            if key != "replay"
        }


def test_no_real_rating_below_2_is_left_anywhere(player: Player) -> None:
    def numbers(value: Any) -> Iterator[float]:
        if isinstance(value, dict | list):
            for item in value.values() if isinstance(value, dict) else value:
                yield from numbers(item)
        elif isinstance(value, float):
            yield value

    found = set(numbers(_export(player)))
    assert SHOWN(1.83) in found
    assert found.isdisjoint({1.8, 1.83})
