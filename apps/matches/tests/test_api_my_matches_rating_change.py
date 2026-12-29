"""The rating change on each of the signed-in player's matches (#465).

``GET /api/v1/me/matches`` gives each match ``rating_change``: the
viewer's own change in what the newest calculation stored for that match,
in singles for a singles match and in overall doubles for every doubles
match (the owner's decision on PR #495, ADR 0101, ADR 0166). Under
set ``v1`` it is the stored delta (ADR 0170). Null when the match does not count now or nothing is stored
for it. Made-up data only.
"""

from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import raw_update
from apps.players.models import GenderDivision, Player
from apps.ratings.models import MatchUpdate, RatingChangeKind, RatingReplay
from apps.ratings.services import update_ratings_for_match
from apps.ratings.tests.builders import MIXED, saved_match
from apps.ratings.tests.factories import (
    make_history,
    make_match_update,
    make_replay,
)
from config.api import api

pytestmark = pytest.mark.django_db

LIST = "/api/v1/me/matches"
CHANGE_KEYS = {"delta", "provisional", "demonstration"}
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}
FIRST_DAY = date(2026, 3, 1)


@pytest.fixture(autouse=True)
def _clear_cache() -> Any:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def signed_in(player: Player) -> Client:
    client = Client()
    client.force_login(player.account)
    return client


def items(player: Player, **params: Any) -> dict[str, dict[str, Any]]:
    response = signed_in(player).get(LIST, params)
    assert response.status_code == 200, response.content
    return {item["code"]: item for item in response.json()["items"]}


def rated(
    match: Match,
    deltas: dict[Player, float],
    *,
    rating_format: str | None = None,
    replay: RatingReplay | None = None,
) -> MatchUpdate:
    """What the engine stored for ``match``, with each player's change, by
    default in the format ``rating_change`` reads: singles, or overall
    doubles. With no ``replay`` it is a live update's row."""
    return make_match_update(
        match,
        replay,
        dict.fromkeys(deltas, (3.5, 50.0)),
        rating_format=rating_format or match.format,
        deltas=deltas,
    )


def live(
    player: Player,
    match: Match,
    rating_format: str | None = None,
    delta: float = 0.125,
) -> MatchUpdate:
    """``rated()`` by a live update, with only ``player``'s change, and the
    history row stored with it, which names the parameter set."""
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        rating_format=rating_format or match.format,
        delta=delta,
    )
    return rated(match, {player: delta}, rating_format=rating_format)


def _singles(**kwargs: Any) -> tuple[Match, Player, Player]:
    match, players = saved_match(
        match_format=MatchFormat.SINGLES, divisions=MENS_SINGLES, **kwargs
    )
    return match, players[Team.A][0], players[Team.B][0]


def test_a_live_update_shows_its_stored_delta_and_labels() -> None:
    match, viewer, _ = _singles()
    live(viewer, match, delta=-0.0371)

    item = items(viewer)[match.public_code]

    assert set(item["rating_change"]) == CHANGE_KEYS
    assert item["rating_change"] == {
        "delta": -0.0371,
        "provisional": True,
        "demonstration": True,
    }


def test_a_replays_change_is_not_provisional() -> None:
    match, viewer, _ = _singles()
    rated(match, {viewer: 0.125}, replay=make_replay())

    assert items(viewer)[match.public_code]["rating_change"]["provisional"] is False


def _own_history_item(viewer: Player, match: Match, rating_format: str) -> Any:
    history = signed_in(viewer).get(
        f"/api/v1/players/{viewer.public_code}/rating-history"
    )
    assert history.status_code == 200
    shown = [
        item
        for item in history.json()["items"]
        if item["match"] == match.public_code and item["rating_format"] == rating_format
    ]
    assert len(shown) == 1
    return shown[0]


def test_a_mixed_match_equals_the_doubles_overall_history_item() -> None:
    match, players = saved_match(
        divisions=MIXED, event=EventFactory.create(kind=EventKind.TOURNAMENT)
    )
    assert match.rating_format == RatingFormat.MIXED_DOUBLES
    update_ratings_for_match(match.pk)
    viewer = players[Team.A][0]

    change = items(viewer)[match.public_code]["rating_change"]
    overall = _own_history_item(viewer, match, RatingFormat.DOUBLES)
    category = _own_history_item(viewer, match, RatingFormat.MIXED_DOUBLES)

    assert change == {
        "delta": overall["delta"],
        "provisional": overall["provisional"],
        "demonstration": True,
    }
    # The category row exists too, and is not the one shown.
    assert category["delta"] is not None


def test_a_singles_match_equals_the_singles_history_item() -> None:
    match, viewer, _ = _singles(event=EventFactory.create(kind=EventKind.TOURNAMENT))
    update_ratings_for_match(match.pk)

    change = items(viewer)[match.public_code]["rating_change"]
    shown = _own_history_item(viewer, match, RatingFormat.SINGLES)

    assert change == {
        "delta": shown["delta"],
        "provisional": shown["provisional"],
        "demonstration": True,
    }


def test_a_mixed_match_shows_doubles_overall_never_its_category() -> None:
    match, players = saved_match(divisions=MIXED)
    assert match.rating_format == RatingFormat.MIXED_DOUBLES
    viewer = players[Team.A][0]
    live(viewer, match, RatingFormat.MIXED_DOUBLES, delta=0.25)

    # Only the category row: overall doubles names no change, so null.
    assert items(viewer)[match.public_code]["rating_change"] is None

    live(viewer, match, RatingFormat.DOUBLES, delta=0.5)

    assert items(viewer)[match.public_code]["rating_change"]["delta"] == 0.5


@pytest.mark.parametrize(
    ("divisions", "category"),
    [
        (
            {Team.A: (GenderDivision.MENS,) * 2, Team.B: (GenderDivision.MENS,) * 2},
            RatingFormat.DOUBLES_MEN,
        ),
        (
            {
                Team.A: (GenderDivision.WOMENS,) * 2,
                Team.B: (GenderDivision.WOMENS,) * 2,
            },
            RatingFormat.DOUBLES_WOMEN,
        ),
    ],
)
def test_a_mens_or_womens_match_shows_doubles_overall(
    divisions: dict[Team, tuple[str, ...]], category: str
) -> None:
    match, players = saved_match(divisions=divisions)
    assert match.rating_format == category
    viewer = players[Team.A][0]
    live(viewer, match, category, delta=0.25)
    live(viewer, match, RatingFormat.DOUBLES, delta=-0.5)

    assert items(viewer)[match.public_code]["rating_change"]["delta"] == -0.5


def test_a_plain_doubles_match_shows_doubles_overall() -> None:
    match, players = saved_match(rating_format=RatingFormat.DOUBLES)
    viewer = players[Team.A][0]
    live(viewer, match, RatingFormat.DOUBLES, delta=0.0625)

    assert items(viewer)[match.public_code]["rating_change"]["delta"] == 0.0625


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_does_not_count_shows_no_change(status: str) -> None:
    match, viewer, _ = _singles()
    live(viewer, match)
    raw_update(match, status=status)

    assert items(viewer)[match.public_code]["rating_change"] is None


def test_a_held_match_shows_no_change() -> None:
    match, viewer, opponent = _singles()
    live(viewer, match)
    other, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [viewer], Team.B: [opponent]},
        played_on=FIRST_DAY + timedelta(days=1),
    )
    MatchFlag.objects.create(
        match=other, duplicate_of=match, reason=FlagReason.POSSIBLE_DUPLICATE
    )

    shown = items(viewer)
    assert shown[match.public_code]["rating_change"] is None
    assert shown[other.public_code]["rating_change"] is None


def test_a_counted_match_with_no_update_shows_no_change() -> None:
    # Not applied yet, or the engine did not count it.
    match, viewer, _ = _singles()
    make_history(viewer, rating_format=RatingFormat.SINGLES)

    assert items(viewer)[match.public_code]["rating_change"] is None


def test_a_change_only_in_the_rating_history_is_not_shown() -> None:
    match, viewer, _ = _singles()
    make_history(
        viewer,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        rating_format=RatingFormat.SINGLES,
        delta=0.5,
    )

    assert items(viewer)[match.public_code]["rating_change"] is None


def test_only_the_viewers_own_change_is_shown() -> None:
    match, viewer, opponent = _singles()
    live(opponent, match, delta=-0.2)

    assert items(viewer)[match.public_code]["rating_change"] is None
    assert items(opponent)[match.public_code]["rating_change"]["delta"] == -0.2


def test_each_match_gets_its_own_change() -> None:
    first, viewer, opponent = _singles()
    second, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [viewer], Team.B: [opponent]},
        played_on=FIRST_DAY + timedelta(days=1),
    )
    live(viewer, first, delta=0.1)
    live(viewer, second, delta=-0.3)

    shown = items(viewer)
    assert shown[first.public_code]["rating_change"]["delta"] == 0.1
    assert shown[second.public_code]["rating_change"]["delta"] == -0.3


def test_the_show_filter_keeps_the_change() -> None:
    # Both teams confirmed it, so it is confirmed from each side (#647).
    match, viewer, _ = _singles(confirm=((Team.A, 0), (Team.B, 0)))
    live(viewer, match, delta=0.75)

    shown = items(viewer, show="confirmed")

    assert shown[match.public_code]["rating_change"]["delta"] == 0.75


def _page_queries(viewer: Player) -> int:
    client = signed_in(viewer)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(LIST, {"limit": 100})
    assert response.status_code == 200
    return len(queries)


def test_the_query_count_does_not_grow_with_the_matches() -> None:
    match, viewer, opponent = _singles()
    live(viewer, match)

    def add(days: range) -> None:
        for n in days:
            made, _ = saved_match(
                match_format=MatchFormat.SINGLES,
                players={Team.A: [viewer], Team.B: [opponent]},
                played_on=FIRST_DAY + timedelta(days=n),
            )
            live(viewer, made, delta=0.01 * n)

    add(range(1, 3))
    few = _page_queries(viewer)
    add(range(3, 15))

    assert _page_queries(viewer) == few


def _component(schema: dict[str, Any], ref: dict[str, Any]) -> dict[str, Any]:
    component: dict[str, Any] = schema["components"]["schemas"][
        ref["$ref"].rsplit("/", 1)[-1]
    ]
    return component


def test_the_operation_documents_the_rating_change() -> None:
    schema = api.get_openapi_schema()
    response = schema["paths"][LIST]["get"]["responses"][200]
    page = _component(schema, response["content"]["application/json"]["schema"])
    item = _component(schema, page["properties"]["items"]["items"])

    assert item["title"] == "MyMatchOut"
    field = item["properties"]["rating_change"]
    assert "newest calculation" in field["description"]
    change = _component(schema, field["anyOf"][0])
    assert set(change["properties"]) == CHANGE_KEYS
    assert change["properties"]["demonstration"]["const"] is True
    assert "rating_format" not in item["properties"]


def test_other_match_responses_carry_no_rating_change() -> None:
    schema = api.get_openapi_schema()
    match_out = schema["components"]["schemas"]["MatchOut"]

    assert "rating_change" not in match_out["properties"]
