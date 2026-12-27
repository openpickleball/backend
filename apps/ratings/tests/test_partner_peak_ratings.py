"""Peak ratings in the partner batch rating lookup (issue #174, ADR 0079).

``include_peaks`` on ``GET /api/v1/partner/ratings`` and in the body of
``POST /api/v1/partner/ratings/lookup`` adds each found player's singles
and doubles peaks. No doubles category and no date: either could be tied to
a match and name a player's gender division or hidden rating. A player OPEN
does not share stays exactly like an unknown one. Made-up data only.
"""

from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.matches.models import RatingFormat, Team
from apps.matches.partner_reads import REQUEST_LINE_MAX
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.api import lookup_partner_ratings
from apps.ratings.models import RatingReplay
from apps.ratings.schemas import (
    PARTNER_RATINGS_GET_ID_LENGTH,
    PARTNER_RATINGS_MAX,
)
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_match_update, make_replay
from apps.ratings.tests.test_partner_ratings import (
    BATCH,
    UNAVAILABLE,
    Scene,
    _hidden,
    _token,
    make_scene,
)
from apps.ratings.tests.test_partner_ratings_by_body import LOOKUP
from apps.ratings.tests.test_partner_ratings_request_line import (
    _platform_ids,
    _request_line,
)
from config.api import api

pytestmark = pytest.mark.django_db

Ask = Callable[..., dict[str, Any]]


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The partner throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def _with_peaks(player: Player) -> None:
    """A mixed doubles match in the window and an older, higher one."""
    replay = make_replay()
    today = timezone.now().date()
    for days, rating in ((30, 4.0), (800, 4.5)):
        match, _ = saved_match(
            players={
                Team.A: [player, PlayerFactory.create()],
                Team.B: [PlayerFactory.create(), PlayerFactory.create()],
            },
            played_on=today - timedelta(days=days),
            rating_format=RatingFormat.MIXED_DOUBLES,
        )
        for rating_format in (RatingFormat.DOUBLES, RatingFormat.MIXED_DOUBLES):
            make_match_update(
                match,
                replay,
                {player: (rating, rating * 20)},
                rating_format=rating_format,
            )


@pytest.fixture
def scene() -> Scene:
    made = make_scene()
    _with_peaks(made.player)
    return made


def _by_query(raw: str, **values: Any) -> dict[str, Any]:
    params = {
        key: str(value).lower() if isinstance(value, bool) else value
        for key, value in values.items()
    }
    response = Client().get(BATCH, params, headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def _by_body(raw: str, **values: Any) -> dict[str, Any]:
    response = Client().post(
        LOOKUP,
        values,
        content_type="application/json",
        headers={"Authorization": f"Bearer {raw}"},
    )
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


both_ways = pytest.mark.parametrize("ask", [_by_query, _by_body])


def _peak(rating: float, reliability: float) -> dict[str, Any]:
    return {
        "rating": rating,
        "reliability": reliability,
        "spec_version": "spec-test",
        "demonstration": True,
        "official": True,
    }


@both_ways
def test_a_found_player_has_their_peaks_with_no_date_or_category(
    scene: Scene, ask: Ask
) -> None:
    body = ask(scene.token(), player=[scene.player.public_code], include_peaks=True)

    (item,) = body["results"]
    assert item["found"] is True
    assert item["peak_ratings"] == {
        "demonstration": True,
        "window_days": 365,
        "window_start": (timezone.now().date() - timedelta(days=365)).isoformat(),
        "minimum_reliability": 60.0,
        "replay": {
            "as_of": "2026-03-31",
            "engine_version": "9.9.9",
            "config_version": "1.0.0",
            "config_fingerprint": "fedcba9876543210",
            "params_version": "v1",
            "spec_version": "spec-test",
        },
        "peaks": {
            "doubles": {
                "window_peak": _peak(4.0, 80.0),
                "lifetime_high": _peak(4.5, 90.0),
            }
        },
    }


@both_ways
def test_the_peaks_are_left_out_unless_asked_for(scene: Scene, ask: Ask) -> None:
    raw = scene.token()
    code = scene.player.public_code

    plain = ask(raw, player=[code])
    refused = ask(raw, player=[code], include_peaks=False)
    asked = ask(raw, player=[code], include_peaks=True)

    assert plain == refused
    (item,) = plain["results"]
    assert item["peak_ratings"] is None
    assert item["ratings"]
    # Nothing else in the answer changes with the option.
    assert {**asked["results"][0], "peak_ratings": None} == item


@both_ways
def test_a_player_with_no_peak_has_an_empty_answer(scene: Scene, ask: Ask) -> None:
    unrated: Player = PlayerFactory.create()

    body = ask(
        scene.token(),
        player=[unrated.public_code, scene.player.public_code],
        include_peaks=True,
    )

    first, second = body["results"]
    assert first["found"] is True
    assert first["peak_ratings"]["peaks"] == {}
    assert first["peak_ratings"]["replay"] is None
    assert first["peak_ratings"]["minimum_reliability"] == 60.0
    assert second["peak_ratings"]["peaks"]


def _doubles_match(player: Player, days: int, values: tuple[float, float]) -> None:
    match, _ = saved_match(
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
        played_on=timezone.now().date() - timedelta(days=days),
    )
    make_match_update(
        match,
        RatingReplay.objects.get(),
        {player: values},
        rating_format=RatingFormat.DOUBLES,
    )


@both_ways
def test_only_matches_from_the_minimum_reliability_count(
    scene: Scene, ask: Ask
) -> None:
    # Higher than either peak, one in the window and one before it.
    _doubles_match(scene.player, 20, (6.0, 59.9))
    _doubles_match(scene.player, 900, (6.5, 10.0))
    unreliable: Player = PlayerFactory.create()
    _doubles_match(unreliable, 20, (5.0, 59.9))
    lapsed: Player = PlayerFactory.create()
    _doubles_match(lapsed, 900, (4.0, 60.0))
    _doubles_match(lapsed, 20, (4.25, 59.9))

    body = ask(
        scene.token(),
        player=[
            scene.player.public_code,
            unreliable.public_code,
            lapsed.public_code,
        ],
        include_peaks=True,
    )

    found = [item["peak_ratings"] for item in body["results"]]
    assert [item["peaks"] for item in found] == [
        {
            "doubles": {
                "window_peak": _peak(4.0, 80.0),
                "lifetime_high": _peak(4.5, 90.0),
            }
        },
        {},
        {"doubles": {"window_peak": None, "lifetime_high": _peak(4.0, 60.0)}},
    ]
    assert [item["minimum_reliability"] for item in found] == [60.0] * 3
    assert found[1]["replay"] is None


@both_ways
@pytest.mark.parametrize("make", UNAVAILABLE)
def test_an_unshared_player_with_peaks_looks_like_an_unknown_one(
    scene: Scene, ask: Ask, make: Callable[[], Player]
) -> None:
    hidden = make()
    _with_peaks(hidden)
    unknown = generate(CodeType.PLAYER)

    body = ask(scene.token(), player=[hidden.public_code, unknown], include_peaks=True)

    first, second = body["results"]
    assert first["peak_ratings"] is None
    assert {**first, "player": None} == {**second, "player": None}


@both_ways
def test_a_platform_player_id_gets_the_same_peaks(scene: Scene, ask: Ask) -> None:
    scene.link(scene.player, "made-up-platform-1")

    body = ask(
        scene.token(),
        player=[scene.player.public_code],
        platform_player_id=["made-up-platform-1"],
        organizer=scene.organizer.public_code,
        include_peaks=True,
    )

    by_code, by_id = body["results"]
    assert by_code["peak_ratings"] == by_id["peak_ratings"]
    assert by_id["peak_ratings"]["peaks"]


@both_ways
def test_the_option_costs_exactly_one_more_query(scene: Scene, ask: Ask) -> None:
    raw = scene.token()
    many: list[Player] = [PlayerFactory.create() for _ in range(20)]
    for player in many[:3]:
        _with_peaks(player)
    batches = [
        [scene.player.public_code],
        [scene.player.public_code, *(player.public_code for player in many)],
        [_hidden().public_code],
        [generate(CodeType.PLAYER)],
    ]

    def count(**values: Any) -> int:
        with CaptureQueriesContext(connection) as queries:
            ask(raw, **values)
        return len(queries.captured_queries)

    plain = {count(player=codes) for codes in batches}
    asked = {count(player=codes, include_peaks=True) for codes in batches}

    assert len(plain) == 1
    assert asked == {plain.pop() + 1}


def test_a_malformed_option_is_a_422(scene: Scene) -> None:
    raw = scene.token()
    headers = {"Authorization": f"Bearer {raw}"}
    code = scene.player.public_code

    by_query = Client().get(
        BATCH, {"player": [code], "include_peaks": "MARKER"}, headers=headers
    )
    by_body = Client().post(
        LOOKUP,
        {"player": [code], "include_peaks": "MARKER"},
        content_type="application/json",
        headers=headers,
    )

    for response, field in (
        (by_query, "query.include_peaks"),
        (by_body, "body.include_peaks"),
    ):
        assert response.status_code == 422
        (error,) = response.json()["errors"]
        assert error["field"] == field
        assert "MARKER" not in response.content.decode()


def test_the_option_needs_no_other_scope(scene: Scene) -> None:
    # A token without ratings:read is refused, as without the option.
    raw = _token(scene.application, "events:read")

    response = Client().get(
        BATCH,
        {"player": [scene.player.public_code], "include_peaks": "true"},
        headers={"Authorization": f"Bearer {raw}"},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


# The GET's request line


def test_the_documented_id_length_still_fits_with_peaks() -> None:
    def line(length: int) -> int:
        return len(_request_line([*_platform_ids(length), "include_peaks=true"]))

    limit = PARTNER_RATINGS_GET_ID_LENGTH
    assert line(limit) <= REQUEST_LINE_MAX < line(limit + 1)
    description = " ".join((lookup_partner_ratings.__doc__ or "").split())
    assert "with `include_peaks=true` or without it" in description


def test_a_full_batch_of_open_codes_fits_with_peaks() -> None:
    codes = [f"player={generate(CodeType.PLAYER)}" for _ in range(PARTNER_RATINGS_MAX)]

    assert len(_request_line([*codes, "include_peaks=true"])) <= REQUEST_LINE_MAX


# The contract


@pytest.fixture
def components() -> dict[str, Any]:
    schemas: dict[str, Any] = api.get_openapi_schema()["components"]["schemas"]
    return schemas


def test_no_partner_peak_schema_has_a_date_of_play(components: dict[str, Any]) -> None:
    assert set(components["PartnerPeakRatingOut"]["properties"]) == {
        "rating",
        "reliability",
        "spec_version",
        "demonstration",
        "official",
    }
    assert set(components["PartnerFormatPeaksOut"]["properties"]) == {
        "window_peak",
        "lifetime_high",
    }
    assert set(components["PartnerPeakRatingsOut"]["properties"]) == {
        "demonstration",
        "window_days",
        "window_start",
        "minimum_reliability",
        "replay",
        "peaks",
    }


def test_the_option_is_documented(components: dict[str, Any]) -> None:
    option = components["PartnerRatingsLookupIn"]["properties"]["include_peaks"]
    result = components["PartnerRatingResultOut"]
    reliability = components["PartnerPeakRatingOut"]["properties"]["reliability"]

    assert option["type"] == "boolean"
    assert option["default"] is False
    assert "include_peaks" not in components["PartnerRatingsLookupIn"].get(
        "required", []
    )
    assert "peak_ratings" in result["required"]
    assert "show its reliability next to it" in reliability["description"]
