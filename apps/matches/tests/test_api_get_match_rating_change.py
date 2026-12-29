"""The rating change on one match the signed-in player played in (#500).

``GET /api/v1/matches/{code}`` gives the match ``rating_change``, the
same object each item of ``GET /api/v1/me/matches`` carries (ADR 0101):
the viewer's own change in what the newest calculation stored for that
match, in singles for a singles match and in overall doubles for every
doubles match (ADR 0166). Under set ``v1`` it is the stored
delta (ADR 0170). Null when the
match does not count now or nothing is stored for it. The page's
explanation of the change is in ``apps/ratings/tests/test_explanations.py``.
Made-up data only.
"""

from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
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
from apps.ratings.match_changes import viewer_rating_changes
from apps.ratings.models import MatchUpdate, RatingChangeKind, RatingReplay
from apps.ratings.services import update_ratings_for_match
from apps.ratings.tests.builders import MIXED, saved_match
from apps.ratings.tests.factories import make_history, make_match_update
from config.api import api

pytestmark = pytest.mark.django_db

PATH = "/api/v1/matches/{code}"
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


def shown(viewer: Player, match: Match) -> dict[str, Any]:
    response = signed_in(viewer).get(PATH.format(code=match.public_code))
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def change(viewer: Player, match: Match) -> Any:
    body = shown(viewer, match)
    assert "rating_change" in body
    return body["rating_change"]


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

    shown_change = change(viewer, match)

    assert set(shown_change) == CHANGE_KEYS
    assert shown_change == {
        "delta": -0.0371,
        "provisional": True,
        "demonstration": True,
    }


def _own_history_item(viewer: Player, match: Match, rating_format: str) -> Any:
    history = signed_in(viewer).get(
        f"/api/v1/players/{viewer.public_code}/rating-history"
    )
    assert history.status_code == 200
    items = [
        item
        for item in history.json()["items"]
        if item["match"] == match.public_code and item["rating_format"] == rating_format
    ]
    assert len(items) == 1
    return items[0]


def test_a_mixed_match_equals_the_doubles_overall_history_item() -> None:
    match, players = saved_match(
        divisions=MIXED, event=EventFactory.create(kind=EventKind.TOURNAMENT)
    )
    assert match.rating_format == RatingFormat.MIXED_DOUBLES
    update_ratings_for_match(match.pk)
    viewer = players[Team.A][0]

    overall = _own_history_item(viewer, match, RatingFormat.DOUBLES)

    assert change(viewer, match) == {
        "delta": overall["delta"],
        "provisional": overall["provisional"],
        "demonstration": True,
    }


def test_a_mixed_match_shows_doubles_overall_never_its_category() -> None:
    match, players = saved_match(divisions=MIXED)
    viewer = players[Team.A][0]
    live(viewer, match, RatingFormat.MIXED_DOUBLES, delta=0.25)

    # Only the category row: overall doubles names no change, so null.
    assert change(viewer, match) is None

    live(viewer, match, RatingFormat.DOUBLES, delta=0.5)

    assert change(viewer, match)["delta"] == 0.5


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

    assert change(viewer, match)["delta"] == -0.5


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
def test_a_mens_or_womens_match_with_only_its_category_row_shows_no_change(
    divisions: dict[Team, tuple[str, ...]], category: str
) -> None:
    match, players = saved_match(divisions=divisions)
    assert match.rating_format == category
    viewer = players[Team.A][0]
    live(viewer, match, category, delta=0.25)

    assert change(viewer, match) is None


def test_a_plain_doubles_match_shows_doubles_overall() -> None:
    match, players = saved_match(rating_format=RatingFormat.DOUBLES)
    viewer = players[Team.A][0]
    live(viewer, match, RatingFormat.DOUBLES, delta=0.0625)

    assert change(viewer, match)["delta"] == 0.0625


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_does_not_count_shows_no_change(status: str) -> None:
    match, viewer, _ = _singles()
    live(viewer, match)
    raw_update(match, status=status)

    assert change(viewer, match) is None


def test_a_held_match_shows_no_change() -> None:
    match, viewer, opponent = _singles()
    live(viewer, match)
    other, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [viewer], Team.B: [opponent]},
        played_on=FIRST_DAY + timedelta(days=1),
    )
    live(viewer, other)
    MatchFlag.objects.create(
        match=other, duplicate_of=match, reason=FlagReason.POSSIBLE_DUPLICATE
    )

    assert change(viewer, match) is None
    assert change(viewer, other) is None


def test_a_counted_match_with_no_update_shows_no_change() -> None:
    # Not applied yet, or the engine did not count it.
    match, viewer, _ = _singles()
    make_history(viewer, rating_format=RatingFormat.SINGLES)

    assert change(viewer, match) is None


def test_a_change_only_in_the_rating_history_is_not_shown() -> None:
    match, viewer, _ = _singles()
    make_history(
        viewer,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        rating_format=RatingFormat.SINGLES,
        delta=0.5,
    )

    assert change(viewer, match) is None


def test_each_participant_sees_only_their_own_change() -> None:
    match, viewer, opponent = _singles()
    rated(match, {viewer: 0.3, opponent: -0.2})

    assert change(viewer, match)["delta"] == 0.3
    assert change(opponent, match)["delta"] == -0.2


def test_a_participant_without_a_row_sees_null_while_the_opponent_has_one() -> None:
    match, viewer, opponent = _singles()
    live(opponent, match, delta=-0.2)

    assert change(viewer, match) is None
    assert change(opponent, match)["delta"] == -0.2


def test_a_non_participant_still_gets_404() -> None:
    match, viewer, _ = _singles()
    live(viewer, match)
    outsider = Client()
    outsider.force_login(UserFactory.create())

    response = outsider.get(PATH.format(code=match.public_code))

    assert response.status_code == 404


def test_the_read_gives_an_outsider_no_change_even_when_a_participant_has_one() -> None:
    # A future widening of who may read the match would still show an
    # outsider nothing: the read filters on the viewer's own Account, not
    # on having a Player or a stored change somewhere.
    match, viewer, _ = _singles()
    live(viewer, match, delta=0.3)
    other_match, outsider, _ = _singles()
    live(outsider, other_match, delta=-0.4)
    both = [match.pk, other_match.pk]

    assert set(viewer_rating_changes(viewer.account, both)) == {match.pk}
    assert set(viewer_rating_changes(outsider.account, both)) == {other_match.pk}
    assert viewer_rating_changes(outsider.account, [match.pk]) == {}


def _component(schema: dict[str, Any], ref: dict[str, Any]) -> dict[str, Any]:
    component: dict[str, Any] = schema["components"]["schemas"][
        ref["$ref"].rsplit("/", 1)[-1]
    ]
    return component


def _ok_schema(schema: dict[str, Any], path: str, method: str) -> dict[str, Any]:
    response = schema["paths"][path][method]["responses"][200]
    return _component(schema, response["content"]["application/json"]["schema"])


def test_the_operation_documents_the_rating_change() -> None:
    schema = api.get_openapi_schema()
    item = _ok_schema(schema, PATH, "get")

    assert item["title"] == "MyMatchPageOut"
    field = item["properties"]["rating_change"]
    change_schema = _component(schema, field["anyOf"][0])
    assert set(change_schema["properties"]) == CHANGE_KEYS


def test_the_change_operations_still_return_match_out() -> None:
    schema = api.get_openapi_schema()
    confirmed = _ok_schema(schema, PATH + "/confirm", "post")

    assert confirmed["title"] == "MatchOut"
    assert "rating_change" not in confirmed["properties"]
