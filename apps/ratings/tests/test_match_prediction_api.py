"""The match prediction at /api/v1/me/match-prediction (#261, ADR 0146).

Signed-in Accounts only, while ``MATCH_PREDICTIONS_ENABLED`` is on. The
caller's own Player is on ``team``. Every player must be one the caller
can see (``PlayerPrivacy.shown_to_signed_in``), or the whole request gets
the same 404 as an unknown or malformed code, after the same work. The
answer is the engine's probability from the stored ratings, as a whole
percent from 1 to 99. Made-up data only.
"""

import json
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from django.core.cache import cache
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from pytest_django.fixtures import Settings

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings import engine_adapter
from apps.ratings.models import RatingState
from apps.ratings.schemas import (
    PREDICTION_NOTE,
    PREDICTION_SINGLES_NOTE,
    PREDICTION_UNAVAILABLE_MESSAGE,
    rating_out,
)
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/match-prediction"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
UNAVAILABLE = {
    "code": "error",
    "message": PREDICTION_UNAVAILABLE_MESSAGE,
    "errors": [],
}


@pytest.fixture(autouse=True)
def _enabled_and_clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    with override_settings(MATCH_PREDICTIONS_ENABLED=True):
        yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def live_state(
    player: Player, rating_format: str = RatingFormat.DOUBLES, **overrides: Any
) -> RatingState:
    """A stored rating from the loaded engine and config."""
    labels = engine_adapter.live_config()
    values: dict[str, Any] = {
        "rating_format": rating_format,
        "engine_version": engine_adapter.engine_version(),
        "config_version": labels.config_version,
        "params_version": labels.params_version,
        "parameter_fingerprint": labels.parameter_fingerprint,
    }
    values.update(overrides)
    return make_state(player, **values)


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def client(me: Player) -> Client:
    return signed_in(me.account)


@pytest.fixture
def partner() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def rivals() -> list[Player]:
    return [PlayerFactory.create(), PlayerFactory.create()]


@pytest.fixture
def rated(me: Player, partner: Player, rivals: list[Player]) -> dict[str, float]:
    """Doubles and singles ratings for all four players."""
    ratings = {
        me.public_code: 3.812,
        partner.public_code: 3.655,
        rivals[0].public_code: 3.402,
        rivals[1].public_code: 3.517,
    }
    for player in (me, partner, *rivals):
        live_state(player, rating=ratings[player.public_code])
        live_state(
            player,
            RatingFormat.SINGLES,
            rating=ratings[player.public_code],
            calculated_as_of=date(2026, 3, 31),
        )
    return ratings


def ask(client: Client, **params: Any) -> Any:
    return client.get(PATH, params)


def doubles_params(
    me: Player, partner: Player, rivals: list[Player], **extra: Any
) -> dict[str, Any]:
    return {
        "format": "doubles",
        "team": [me.public_code, partner.public_code],
        "opponents": [rivals[0].public_code, rivals[1].public_code],
        **extra,
    }


def singles_params(me: Player, rival: Player, **extra: Any) -> dict[str, Any]:
    return {
        "format": "singles",
        "team": [me.public_code],
        "opponents": [rival.public_code],
        **extra,
    }


def expected_percent(
    rating_format: str,
    team: list[tuple[str, float]],
    opponents: list[tuple[str, float]],
    game_target: int = 11,
    win_by: int = 2,
    best_of: int = 1,
) -> int:
    probability = engine_adapter.predict_match_win(
        rating_format,
        team,
        opponents,
        scoring_type="side_out",
        game_target=game_target,
        win_by=win_by,
        best_of=best_of,
    )
    return min(99, max(1, round(probability * 100)))


def rating_json(state: RatingState, *, own: bool) -> Any:
    """The rating as the API's JSON encoder writes it."""
    state.refresh_from_db()
    return json.loads(
        json.dumps(rating_out(state, own=own).model_dump(), cls=DjangoJSONEncoder)
    )


# The answer


def test_a_doubles_answer(
    client: Client,
    me: Player,
    partner: Player,
    rivals: list[Player],
    rated: dict[str, float],
) -> None:
    response = ask(client, **doubles_params(me, partner, rivals))

    assert response.status_code == 200
    assert response["Cache-Control"] == (
        "max-age=0, no-cache, no-store, must-revalidate, private"
    )
    body = response.json()
    team = [(p.public_code, rated[p.public_code]) for p in (me, partner)]
    opponents = [(p.public_code, rated[p.public_code]) for p in rivals]
    states = {
        s.player_id: s for s in RatingState.objects.filter(rating_format="doubles")
    }
    assert body == {
        "format": "doubles",
        "scoring_type": "side_out",
        "game_target": 11,
        "win_by": 2,
        "best_of": 1,
        "win_percent": expected_percent("doubles", team, opponents),
        "players": [
            {
                "code": me.public_code,
                "side": "team",
                "rating": rating_json(states[me.pk], own=True),
            },
            {
                "code": partner.public_code,
                "side": "team",
                "rating": rating_json(states[partner.pk], own=False),
            },
            *(
                {
                    "code": rival.public_code,
                    "side": "opponents",
                    "rating": rating_json(states[rival.pk], own=False),
                }
                for rival in rivals
            ),
        ],
        "unrated": [],
        "provisional": True,
        "demonstration": True,
        "note": PREDICTION_NOTE,
    }


def test_a_singles_answer_says_its_odds_are_unchecked(
    client: Client, me: Player, rivals: list[Player], rated: dict[str, float]
) -> None:
    response = ask(
        client, **singles_params(me, rivals[0], game_target=15, win_by=1, best_of=3)
    )

    assert response.status_code == 200
    body = response.json()
    assert body["format"] == "singles"
    assert (body["game_target"], body["win_by"], body["best_of"]) == (15, 1, 3)
    assert body["win_percent"] == expected_percent(
        "singles",
        [(me.public_code, rated[me.public_code])],
        [(rivals[0].public_code, rated[rivals[0].public_code])],
        game_target=15,
        win_by=1,
        best_of=3,
    )
    # Singles states were replayed, so none is provisional.
    assert body["provisional"] is False
    assert body["note"] == f"{PREDICTION_NOTE} {PREDICTION_SINGLES_NOTE}"
    assert [p["side"] for p in body["players"]] == ["team", "opponents"]


def test_the_note_says_pilot_ratings_once_the_pilot_opens(
    client: Client,
    settings: Settings,
    me: Player,
    partner: Player,
    rivals: list[Player],
    rated: dict[str, float],
) -> None:
    doubles = doubles_params(me, partner, rivals)
    singles = singles_params(me, rivals[0])
    before = ask(client, **doubles).json()

    settings.PILOT_OPEN = True
    after = ask(client, **doubles).json()

    pilot = (
        "An estimate from pilot ratings, not a promise. Live ratings are "
        "provisional between replays, so the estimate can change."
    )
    assert after == {**before, "note": pilot}
    assert after["demonstration"] is True
    assert ask(client, **singles).json()["note"] == (
        f"{pilot} {PREDICTION_SINGLES_NOTE}"
    )


def test_codes_in_any_case_and_with_hyphens_are_answered(
    client: Client, me: Player, rivals: list[Player], rated: dict[str, float]
) -> None:
    params = singles_params(me, rivals[0])
    params["opponents"] = [rivals[0].public_code.lower()]

    response = ask(client, **params)

    assert response.status_code == 200
    assert response.json()["players"][1]["code"] == rivals[0].public_code


def test_the_percent_stays_between_1_and_99(
    client: Client, me: Player, rivals: list[Player]
) -> None:
    live_state(me, RatingFormat.SINGLES, rating=7.9)
    live_state(rivals[0], RatingFormat.SINGLES, rating=2.1)

    strong = ask(client, **singles_params(me, rivals[0], best_of=5))
    rival_client = signed_in(rivals[0].account)
    weak = ask(
        rival_client,
        format="singles",
        team=[rivals[0].public_code],
        opponents=[me.public_code],
        best_of=5,
    )

    assert strong.json()["win_percent"] == 99
    assert weak.json()["win_percent"] == 1


def test_a_player_with_no_rating_gets_no_percent(
    client: Client, me: Player, partner: Player, rivals: list[Player]
) -> None:
    for player in (me, partner, rivals[0]):
        live_state(player)

    response = ask(client, **doubles_params(me, partner, rivals))

    assert response.status_code == 200
    body = response.json()
    assert body["win_percent"] is None
    assert body["unrated"] == [rivals[1].public_code]
    assert body["players"][3] == {
        "code": rivals[1].public_code,
        "side": "opponents",
        "rating": None,
    }
    assert body["players"][2]["rating"] is not None


def test_an_unrated_player_calls_no_engine(
    client: Client,
    me: Player,
    rivals: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_state(me, RatingFormat.SINGLES)

    def refuse(*args: object, **kwargs: object) -> float:
        raise AssertionError("the engine was called")

    monkeypatch.setattr(engine_adapter, "predict_match_win", refuse)
    response = ask(client, **singles_params(me, rivals[0]))

    assert response.status_code == 200
    assert response.json()["win_percent"] is None


def test_a_player_aged_13_to_17_is_answered_like_an_adult(
    client: Client, me: Player
) -> None:
    minor = PlayerFactory.create(minor=True)
    live_state(me, RatingFormat.SINGLES)
    live_state(minor, RatingFormat.SINGLES)

    response = ask(client, **singles_params(me, minor))

    assert response.status_code == 200
    assert response.json()["win_percent"] is not None


def test_a_minor_may_ask_about_their_own_match(me: Player) -> None:
    minor = PlayerFactory.create(minor=True)
    live_state(me, RatingFormat.SINGLES)
    live_state(minor, RatingFormat.SINGLES)

    response = ask(signed_in(minor.account), **singles_params(minor, me))

    assert response.status_code == 200


def test_a_rating_from_another_engine_gets_503(
    client: Client, me: Player, rivals: list[Player]
) -> None:
    live_state(me, RatingFormat.SINGLES)
    live_state(rivals[0], RatingFormat.SINGLES, engine_version="9.9.9")

    response = ask(client, **singles_params(me, rivals[0]))

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE
    assert "no-store" in response["Cache-Control"]


@pytest.mark.parametrize(
    "field", ["engine_version", "config_version", "parameter_fingerprint"]
)
def test_each_provenance_label_must_match_the_loaded_engine(
    client: Client, me: Player, rivals: list[Player], field: str
) -> None:
    live_state(me, RatingFormat.SINGLES, **{field: "made-up-label"})
    live_state(rivals[0], RatingFormat.SINGLES)

    response = ask(client, **singles_params(me, rivals[0]))

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE


def test_an_unrated_player_comes_before_a_stale_rating(
    client: Client, me: Player, rivals: list[Player]
) -> None:
    live_state(me, RatingFormat.SINGLES, engine_version="9.9.9")

    response = ask(client, **singles_params(me, rivals[0]))

    assert response.status_code == 200
    assert response.json()["win_percent"] is None


def test_nothing_is_stored(
    client: Client, me: Player, rivals: list[Player], rated: dict[str, float]
) -> None:
    with CaptureQueriesContext(connection) as queries:
        response = ask(client, **singles_params(me, rivals[0]))

    assert response.status_code == 200
    writes = [
        q["sql"]
        for q in queries.captured_queries
        if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        and "django_session" not in q["sql"]
    ]
    assert writes == []


# Who gets the 404


def _hidden_inactive(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


def test_a_hidden_partner_gets_the_unknown_code_404(
    client: Client,
    me: Player,
    partner: Player,
    rivals: list[Player],
    rated: dict[str, float],
) -> None:
    _hidden_inactive(partner)

    hidden = ask(client, **doubles_params(me, partner, rivals))
    params = doubles_params(me, partner, rivals)
    params["team"] = [me.public_code, generate(CodeType.PLAYER)]
    unknown = ask(client, **params)

    assert hidden.status_code == unknown.status_code == 404
    assert hidden.json() == unknown.json() == NOT_FOUND
    assert hidden.content == unknown.content
    # Only the time and the request id may differ.
    varying = {"Expires", "X-Request-ID"}
    assert {k: v for k, v in hidden.headers.items() if k not in varying} == {
        k: v for k, v in unknown.headers.items() if k not in varying
    }
    assert set(hidden.headers) == set(unknown.headers)


def test_a_deleted_account_gets_the_404(
    client: Client,
    me: Player,
    rivals: list[Player],
    rated: dict[str, float],
    django_capture_on_commit_callbacks: Any,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        delete_account(rivals[0].account, actor=rivals[0].account)

    response = ask(client, **singles_params(me, rivals[0]))

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_an_inactive_opponent_gets_the_404(
    client: Client, me: Player, rivals: list[Player], rated: dict[str, float]
) -> None:
    _hidden_inactive(rivals[0])

    response = ask(client, **singles_params(me, rivals[0]))

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


@pytest.mark.parametrize("value", ["P-1234", "made up", "x"])
def test_a_malformed_code_gets_the_same_404(
    client: Client, me: Player, rivals: list[Player], value: str
) -> None:
    params = singles_params(me, rivals[0])
    params["opponents"] = [value]

    response = ask(client, **params)

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_a_match_code_in_place_of_a_player_gets_the_404(
    client: Client, me: Player
) -> None:
    response = ask(
        client,
        format="singles",
        team=[me.public_code],
        opponents=[generate(CodeType.MATCH)],
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_hidden_and_unknown_do_the_same_work(
    client: Client,
    me: Player,
    partner: Player,
    rivals: list[Player],
    rated: dict[str, float],
) -> None:
    _hidden_inactive(rivals[1])
    hidden_params = doubles_params(me, partner, rivals)
    unknown_params = doubles_params(me, partner, rivals)
    unknown_params["opponents"] = [rivals[0].public_code, generate(CodeType.PLAYER)]

    with CaptureQueriesContext(connection) as hidden_queries:
        hidden = ask(client, **hidden_params)
    with CaptureQueriesContext(connection) as unknown_queries:
        unknown = ask(client, **unknown_params)

    assert hidden.status_code == unknown.status_code == 404
    assert hidden.content == unknown.content
    assert len(hidden_queries) == len(unknown_queries)
    for queries in (hidden_queries, unknown_queries):
        assert not any(
            "ratings_ratingstate" in q["sql"] for q in queries.captured_queries
        )


def test_a_hidden_player_calls_no_engine(
    client: Client,
    me: Player,
    rivals: list[Player],
    rated: dict[str, float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _hidden_inactive(rivals[0])

    def refuse(*args: object, **kwargs: object) -> float:
        raise AssertionError("the engine was called")

    monkeypatch.setattr(engine_adapter, "predict_match_win", refuse)
    response = ask(client, **singles_params(me, rivals[0]))

    assert response.status_code == 404


# A request wrong in itself


@pytest.mark.parametrize(
    ("rating_format", "team_size", "opponents_size"),
    [
        ("singles", 2, 1),
        ("singles", 1, 2),
        ("doubles", 1, 2),
        ("doubles", 2, 1),
        ("doubles", 2, 3),
    ],
)
def test_a_wrong_team_size_gets_422(
    client: Client,
    me: Player,
    rating_format: str,
    team_size: int,
    opponents_size: int,
) -> None:
    team = [me.public_code] + [generate(CodeType.PLAYER) for _ in range(team_size - 1)]
    opponents = [generate(CodeType.PLAYER) for _ in range(opponents_size)]

    response = ask(client, format=rating_format, team=team, opponents=opponents)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert [e["code"] for e in body["errors"]] == ["team_size"]
    for code in (*team, *opponents):
        assert code not in response.content.decode()


def test_a_repeated_code_gets_422(client: Client, me: Player) -> None:
    rival = generate(CodeType.PLAYER)

    response = ask(
        client,
        format="doubles",
        team=[me.public_code, rival],
        opponents=[rival.lower(), generate(CodeType.PLAYER)],
    )

    assert response.status_code == 422
    assert [e["code"] for e in response.json()["errors"]] == ["duplicate_player"]
    assert rival not in response.content.decode()


def test_the_caller_must_be_on_the_team(client: Client, me: Player) -> None:
    response = ask(
        client,
        format="singles",
        team=[generate(CodeType.PLAYER)],
        opponents=[me.public_code],
    )

    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == ["query.team"]
    assert me.public_code not in response.content.decode()


def test_an_account_with_no_player_gets_422(rivals: list[Player]) -> None:
    client = signed_in(UserFactory.create())

    response = ask(
        client,
        format="singles",
        team=[rivals[0].public_code],
        opponents=[rivals[1].public_code],
    )

    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == ["query.team"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scoring_type", "rally"),
        ("format", "mixed_doubles"),
        ("format", "doubles_men"),
        ("game_target", "12"),
        ("win_by", "3"),
        ("best_of", "2"),
    ],
)
def test_a_value_not_offered_gets_invalid_choice(
    client: Client, me: Player, rivals: list[Player], field: str, value: str
) -> None:
    params = singles_params(me, rivals[0])
    params[field] = value

    response = ask(client, **params)

    assert response.status_code == 422
    errors = response.json()["errors"]
    assert [(e["field"], e["code"]) for e in errors] == [
        (f"query.{field}", "invalid_choice")
    ]


def test_a_score_cap_is_not_a_parameter(
    client: Client, me: Player, rivals: list[Player], rated: dict[str, float]
) -> None:
    response = ask(client, **singles_params(me, rivals[0], score_cap=15))

    # An unknown query parameter is ignored, as on every operation.
    assert response.status_code == 200


def test_a_wrong_request_reads_no_other_player(client: Client, me: Player) -> None:
    others = [PlayerFactory.create() for _ in range(3)]

    with CaptureQueriesContext(connection) as queries:
        response = ask(
            client,
            format="doubles",
            team=[me.public_code],
            opponents=[p.public_code for p in others],
        )

    assert response.status_code == 422
    for query in queries.captured_queries:
        for other in others:
            assert other.public_code not in query["sql"]


# The order of the answers


def test_a_malformed_code_comes_before_a_wrong_team_size(
    client: Client, me: Player
) -> None:
    response = ask(
        client,
        format="singles",
        team=[me.public_code, "P-1234"],
        opponents=[generate(CodeType.PLAYER)],
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_a_malformed_code_comes_before_a_value_not_offered(
    client: Client, me: Player
) -> None:
    response = ask(
        client,
        format="singles",
        team=[me.public_code],
        opponents=["P-1234"],
        scoring_type="rally",
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_a_wrong_team_size_comes_before_an_unknown_code(
    client: Client, me: Player
) -> None:
    response = ask(
        client,
        format="singles",
        team=[me.public_code],
        opponents=[generate(CodeType.PLAYER), generate(CodeType.PLAYER)],
    )

    assert response.status_code == 422


def test_a_hidden_player_comes_before_an_unrated_one(
    client: Client, me: Player, partner: Player, rivals: list[Player]
) -> None:
    live_state(me)
    _hidden_inactive(rivals[0])

    response = ask(client, **doubles_params(me, partner, rivals))

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


# Sign-in and the flag


def test_a_signed_out_request_gets_401(
    me: Player, rivals: list[Player], rated: dict[str, float]
) -> None:
    response = ask(Client(), **singles_params(me, rivals[0]))

    assert response.status_code == 401


@override_settings(MATCH_PREDICTIONS_ENABLED=False)
@pytest.mark.parametrize(
    "signed",
    [True, False],
    ids=["signed-in", "signed-out"],
)
def test_with_the_flag_off_every_request_gets_the_same_404(
    me: Player, rivals: list[Player], rated: dict[str, float], signed: bool
) -> None:
    client = signed_in(me.account) if signed else Client()
    requests = [
        singles_params(me, rivals[0]),
        {"format": "mixed_doubles"},
        {**singles_params(me, rivals[0]), "opponents": ["P-1234"]},
        {},
    ]

    for params in requests:
        with CaptureQueriesContext(connection) as queries:
            response = ask(client, **params)
        assert response.status_code == 404
        assert response.json() == NOT_FOUND
        # The session middleware reads the session for every request; the
        # operation itself runs no query.
        assert [
            q["sql"]
            for q in queries.captured_queries
            if '"django_session"' not in q["sql"]
        ] == []
