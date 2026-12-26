"""The score simulation at /api/v1/me/rating-simulation (#736, ADR 0160).

Signed-in Accounts only, while ``RATING_SIMULATIONS_ENABLED`` is on. The
answer is the caller's own change for one finished score: exactly the change
the same real match then stores. Every player must be one the caller can see,
or the whole request gets the unknown-code 404 before any rating or engine
state is read, since the change and the scores would let someone work out a
hidden rating. Made-up data only.
"""

import logging
import threading
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import open_engine
import pytest
from django.core.cache import cache
from django.db import connection, transaction
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.tests.factories import UserFactory
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    MatchFormat,
    RatingFormat,
    Team,
)
from apps.matches.services import advisory_lock
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings import engine_adapter, simulations
from apps.ratings.models import EngineSnapshot, RatingHistory, RatingState
from apps.ratings.schemas import (
    SIMULATION_LOWERING_WIN,
    SIMULATION_NOT_COUNTED,
    SIMULATION_NOTE,
    SIMULATION_REPEAT_LIMIT,
    SIMULATION_SELF_REPORTED_NOTE,
    SIMULATION_SINGLES_NOTE,
    SIMULATION_UNAVAILABLE_MESSAGE,
    RatingSimulationQuery,
)
from apps.ratings.services import LiveUpdateOutcome, update_ratings_for_match
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.test_match_prediction_api import live_state, signed_in
from apps.ratings.tests.test_rating_simulation_engine import (
    CONFIG,
    engine_match,
    settled_engine,
)
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/rating-simulation"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
UNAVAILABLE = {
    "code": "error",
    "message": SIMULATION_UNAVAILABLE_MESSAGE,
    "errors": [],
}
PINNED_NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _enabled_and_clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    with override_settings(RATING_SIMULATIONS_ENABLED=True):
        yield
    cache.clear()


@pytest.fixture
def four() -> list[Player]:
    """The caller, their partner, and two opponents."""
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def client(four: list[Player]) -> Client:
    return signed_in(four[0].account)


def _codes(players: list[Player]) -> tuple[str, ...]:
    return tuple(str(player.public_code) for player in players)


def store_snapshot(engine: open_engine.RatingEngine) -> EngineSnapshot:
    """``engine``'s state as the row a live update builds on."""
    labels = engine_adapter.live_config()
    row: EngineSnapshot = EngineSnapshot.objects.create(
        parameter_fingerprint=labels.parameter_fingerprint,
        config_fingerprint=labels.config_fingerprint,
        config_version=labels.config_version,
        params_version=labels.params_version,
        engine_version=engine_adapter.engine_version(),
        snapshot=engine.to_snapshot(),
    )
    return row


def settle(
    team: list[Player], opponents: list[Player], **state: Any
) -> open_engine.RatingEngine:
    """Store ratings and engine state for players whose ``team`` usually wins
    clearly. Returns the engine, to record the real match on."""
    engine = settled_engine(_codes(team), _codes(opponents))
    store_snapshot(engine)
    rating_format = RatingFormat.SINGLES if len(team) == 1 else RatingFormat.DOUBLES
    for player in (*team, *opponents):
        live_state(player, rating_format, **state)
    return engine


def params(
    team: list[Player] | tuple[str, ...],
    opponents: list[Player] | tuple[str, ...],
    **extra: Any,
) -> dict[str, Any]:
    ours, theirs = (
        [str(getattr(player, "public_code", player)) for player in side]
        for side in (team, opponents)
    )
    return {
        "format": "singles" if len(ours) == 1 else "doubles",
        "team": ours,
        "opponents": theirs,
        "match_type": "league",
        "games": ["11-7"],
        **extra,
    }


def ask(client: Client, values: dict[str, Any]) -> Any:
    return client.get(PATH, values)


def errors(response: Any) -> list[tuple[str, str]]:
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    return [(error["field"], error["code"]) for error in body["errors"]]


def hide(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


def refuse_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the engine was called")

    monkeypatch.setattr(engine_adapter, "simulate_change", refuse)


# The answer


def _stored_rows() -> list[list[dict[str, Any]]]:
    return [
        [dict(row) for row in model.objects.order_by("pk").values()]
        for model in (EngineSnapshot, RatingState, RatingHistory)
    ]


@pytest.mark.parametrize("side", [Team.A, Team.B])
@pytest.mark.parametrize(
    ("match_format", "match_type"),
    [
        (MatchFormat.DOUBLES, "tournament"),
        (MatchFormat.SINGLES, "tournament"),
        (MatchFormat.DOUBLES, "self_reported"),
    ],
)
def test_the_change_is_the_one_the_real_match_then_stores(
    match_format: MatchFormat, match_type: str, side: Team
) -> None:
    """Mixed doubles included: no category is asked for."""
    today = timezone.now().date()
    event = (
        EventFactory.create(kind=EventKind.TOURNAMENT)
        if match_type == "tournament"
        else None
    )
    both = [(Team.A, 0), (Team.B, 0)]
    first, players = saved_match(
        match_format=match_format,
        event=event,
        confirm=both,
        played_on=today - timedelta(days=20),
    )
    real, _ = saved_match(
        match_format=match_format,
        event=event,
        confirm=both,
        players=players,
        played_on=today,
        games=((11, 7), (9, 11), (12, 10)),
    )
    assert real.match_type == match_type
    if match_format == MatchFormat.DOUBLES:
        assert real.rating_format == RatingFormat.MIXED_DOUBLES
    assert update_ratings_for_match(first.pk) == LiveUpdateOutcome.UPDATED
    before = _stored_rows()
    me = players[side][0]
    other = Team.B if side == Team.A else Team.A
    games = ["11-7", "9-11", "12-10"]
    if side == Team.B:
        games = ["7-11", "11-9", "10-12"]

    response = ask(
        signed_in(me.account),
        params(
            players[side], players[other], match_type=match_type, games=games, best_of=3
        ),
    )

    assert response.status_code == 200, response.json()
    assert _stored_rows() == before
    assert update_ratings_for_match(real.pk) == LiveUpdateOutcome.UPDATED
    stored = RatingHistory.objects.get(
        match=real, player=me, rating_format=match_format.value
    )
    assert response.json()["outcome"] == "estimated"
    assert response.json()["change"] == stored.delta != 0


def test_a_doubles_answer_holds_only_the_callers_change(
    client: Client, four: list[Player]
) -> None:
    engine = settle(four[:2], four[2:], calculated_as_of=date(2026, 3, 31))

    response = ask(client, params(four[:2], four[2:], games=["11-0"]))

    assert response.status_code == 200
    assert response["Cache-Control"] == (
        "max-age=0, no-cache, no-store, must-revalidate, private"
    )
    real = engine.record(
        engine_match(
            "real",
            _codes(four[:2]),
            _codes(four[2:]),
            (11, 0),
            played_on=timezone.now().date(),
        )
    )
    # The whole body: no other player's change, rating, or date.
    assert response.json() == {
        "format": "doubles",
        "match_type": "league",
        "scoring_type": "side_out",
        "game_target": 11,
        "win_by": 2,
        "best_of": 1,
        "games": [{"team": 11, "opponents": 0}],
        "outcome": "estimated",
        "change": real.deltas[str(four[0].public_code)],
        "explanation": None,
        "unrated": [],
        "provisional": False,
        "demonstration": True,
        "note": SIMULATION_NOTE,
    }
    assert response.json()["change"] > 0


def test_a_win_that_lowers_the_rating_says_why(
    client: Client, four: list[Player]
) -> None:
    settle(four[:2], four[2:])

    body = ask(client, params(four[:2], four[2:], games=["11-9"])).json()

    assert body["change"] < 0
    assert body["explanation"] == SIMULATION_LOWERING_WIN


def test_a_loss_that_lowers_the_rating_needs_no_explanation(
    client: Client, four: list[Player]
) -> None:
    settle(four[:2], four[2:])

    body = ask(
        client,
        params(four[:2], four[2:], games=["11-0", "9-11", "9-11"], best_of=3),
    ).json()

    assert body["outcome"] == "estimated"
    assert body["explanation"] is None


def test_a_singles_answer_says_it_is_unchecked(
    client: Client, four: list[Player]
) -> None:
    settle([four[0]], [four[2]])

    body = ask(client, params([four[0]], [four[2]])).json()

    assert body["change"] is not None
    assert body["note"] == f"{SIMULATION_NOTE} {SIMULATION_SINGLES_NOTE}"


def test_a_self_reported_answer_says_what_it_assumes(
    client: Client, four: list[Player]
) -> None:
    settle([four[0]], [four[2]])

    body = ask(client, params([four[0]], [four[2]], match_type="self_reported")).json()

    assert body["change"] is not None
    assert body["note"] == (
        f"{SIMULATION_NOTE} {SIMULATION_SELF_REPORTED_NOTE} {SIMULATION_SINGLES_NOTE}"
    )


def test_the_note_says_pilot_ratings_once_the_pilot_opens(
    client: Client, settings: Settings, four: list[Player]
) -> None:
    settle(four[:2], four[2:])
    doubles = params(four[:2], four[2:])
    singles = params([four[0]], [four[2]], match_type="self_reported")
    before = ask(client, doubles).json()

    settings.PILOT_OPEN = True
    after = ask(client, doubles).json()

    pilot = (
        "An estimate from pilot ratings, not a promise. The real change can "
        "differ: any match rated first changes the starting point, and a later "
        "recalculation can too."
    )
    assert after == {**before, "note": pilot}
    assert after["demonstration"] is True
    assert ask(client, singles).json()["note"] == (
        f"{pilot} {SIMULATION_SELF_REPORTED_NOTE} {SIMULATION_SINGLES_NOTE}"
    )


def test_each_match_type_is_answered(client: Client, four: list[Player]) -> None:
    settle(four[:2], four[2:])

    changes = [
        ask(client, params(four[:2], four[2:], match_type=kind)).json()["change"]
        for kind in ("tournament", "league", "rec_verified", "self_reported")
    ]

    assert len(set(changes)) == 4


def test_over_the_repeat_limit_there_is_no_change(
    client: Client, four: list[Player]
) -> None:
    team, opponents = four[:2], four[2:]
    engine = settled_engine(_codes(team), _codes(opponents))
    for number in range(CONFIG.self_reported_max_repeats):
        engine.record(
            engine_match(
                f"repeat-{number}",
                _codes(team),
                _codes(opponents),
                (11, 9),
                played_on=timezone.now().date(),
                match_type=open_engine.MatchType.SELF_REPORTED,
            )
        )
    store_snapshot(engine)
    for player in four:
        live_state(player)

    body = ask(client, params(team, opponents, match_type="self_reported")).json()

    assert body["outcome"] == "repeat_limit"
    assert body["change"] is None
    assert body["explanation"] == SIMULATION_REPEAT_LIMIT


def test_any_other_reason_not_to_count_gives_no_change(
    client: Client, four: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    settle(four[:2], four[2:])
    monkeypatch.setattr(
        engine_adapter,
        "simulate_change",
        lambda *args, **kwargs: engine_adapter.SimulatedChange(None, "made_up"),
    )

    body = ask(client, params(four[:2], four[2:])).json()

    assert body["outcome"] == "not_counted"
    assert body["change"] is None
    assert body["explanation"] == SIMULATION_NOT_COUNTED
    assert "made_up" not in str(body)


@pytest.mark.parametrize("live_player", [0, 3])
def test_it_is_provisional_when_any_rating_is(
    client: Client, four: list[Player], live_player: int
) -> None:
    settle(four[:2], four[2:], calculated_as_of=date(2026, 3, 31))
    state = RatingState.objects.get(player=four[live_player])
    state.calculated_as_of = None
    state.save()

    assert ask(client, params(four[:2], four[2:])).json()["provisional"] is True


def test_players_aged_13_to_17_are_answered_like_adults() -> None:
    minor = PlayerFactory.create(minor=True)
    adult = PlayerFactory.create()
    settle([minor], [adult])

    mine = ask(signed_in(minor.account), params([minor], [adult]))
    theirs = ask(signed_in(adult.account), params([adult], [minor], games=["7-11"]))

    assert mine.json()["outcome"] == theirs.json()["outcome"] == "estimated"


def test_an_unrated_player_gives_no_change_and_reads_no_engine_state(
    client: Client, four: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse_engine(monkeypatch)
    # A stale rating does not come first.
    live_state(four[0], engine_version="9.9.9")
    live_state(four[1])
    live_state(four[2])

    with CaptureQueriesContext(connection) as queries:
        response = ask(client, params(four[:2], four[2:]))

    assert response.status_code == 200
    body = response.json()
    assert body["outcome"] == "unrated"
    assert body["change"] is None
    assert body["explanation"] is None
    assert body["unrated"] == [four[3].public_code]
    assert not any("enginesnapshot" in q["sql"] for q in queries.captured_queries)


# Nothing is stored, locked, or logged


def test_nothing_is_written_and_the_snapshot_is_not_locked(
    client: Client, four: list[Player], caplog: pytest.LogCaptureFixture
) -> None:
    settle(four[:2], four[2:])

    with (
        caplog.at_level(logging.DEBUG, logger="apps"),
        CaptureQueriesContext(connection) as queries,
    ):
        response = ask(client, params(four[:2], four[2:]))

    assert response.status_code == 200
    statements = [
        q["sql"] for q in queries.captured_queries if "django_session" not in q["sql"]
    ]
    assert not any(
        sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        for sql in statements
    )
    snapshot_reads = [sql for sql in statements if "enginesnapshot" in sql]
    assert len(snapshot_reads) == 1
    assert "FOR " not in snapshot_reads[0]
    assert "config_fingerprint" not in snapshot_reads[0]
    assert not any(
        str(player.public_code) in record.getMessage()
        for record in caplog.records
        if record.name.startswith("apps")
        for player in four
    )


# Who gets the 404


def test_a_hidden_player_and_an_unknown_code_do_the_same_work(
    client: Client, four: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    settle(four[:2], four[2:])
    refuse_engine(monkeypatch)
    hide(four[3])
    hidden_params = params(four[:2], four[2:])
    unknown_params = params(
        four[:2], (str(four[2].public_code), generate(CodeType.PLAYER))
    )

    with CaptureQueriesContext(connection) as hidden_queries:
        hidden = ask(client, hidden_params)
    with CaptureQueriesContext(connection) as unknown_queries:
        unknown = ask(client, unknown_params)

    assert hidden.status_code == unknown.status_code == 404
    assert hidden.json() == NOT_FOUND
    assert hidden.content == unknown.content
    varying = {"Expires", "X-Request-ID"}
    assert {k: v for k, v in hidden.headers.items() if k not in varying} == {
        k: v for k, v in unknown.headers.items() if k not in varying
    }
    assert len(hidden_queries) == len(unknown_queries)
    for queries in (hidden_queries, unknown_queries):
        for query in queries.captured_queries:
            assert "ratings_" not in query["sql"]
            assert "advisory" not in query["sql"]


@pytest.mark.parametrize("hidden", [1, 2])
def test_any_hidden_player_gets_the_404(
    client: Client, four: list[Player], hidden: int
) -> None:
    settle(four[:2], four[2:])
    hide(four[hidden])

    response = ask(client, params(four[:2], four[2:]))

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_a_hidden_player_comes_before_an_unrated_one(
    client: Client, four: list[Player]
) -> None:
    live_state(four[0])
    hide(four[2])

    assert ask(client, params(four[:2], four[2:])).status_code == 404


def test_a_malformed_code_gets_the_404_before_any_422(
    client: Client, four: list[Player]
) -> None:
    response = ask(
        client,
        {
            "format": "made up",
            "team": [str(four[0].public_code)],
            "opponents": ["P-1234"],
            "games": ["x"],
        },
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


# A request wrong in itself


def test_wrong_teams_get_the_predictions_422(
    client: Client, four: list[Player]
) -> None:
    me, partner = _codes(four[:2])
    rival = generate(CodeType.PLAYER)

    wrong_size = ask(client, params((me,), (rival, partner)))
    repeated = ask(client, params((me, partner), (rival, rival)))
    not_mine = ask(client, params((partner,), (me,)))

    assert errors(wrong_size) == [("query.opponents", "team_size")]
    assert errors(repeated) == [("query.opponents", "duplicate_player")]
    assert errors(not_mine) == [("query.team", "invalid")]
    for response in (wrong_size, repeated, not_mine):
        assert not any(
            code in response.content.decode() for code in (me, partner, rival)
        )


def test_an_account_with_no_player_gets_422(four: list[Player]) -> None:
    response = ask(signed_in(UserFactory.create()), params([four[0]], [four[1]]))

    assert errors(response) == [("query.team", "invalid")]


@pytest.mark.parametrize(
    ("games", "extra", "expected"),
    [
        (["9-7"], {}, [("query.games.0", "target_not_reached")]),
        (["11-10"], {}, [("query.games.0", "not_won_by_two")]),
        (["11-11"], {}, [("query.games.0", "tie")]),
        (["11-7"], {"best_of": 3}, [("query.games", "not_decided")]),
        (
            ["11-7", "11-7", "11-7"],
            {"best_of": 3},
            [("query.games.2", "game_after_decided")],
        ),
        # Every game's problem, not only the first.
        (
            ["11-10", "11-7", "5-5"],
            {"best_of": 3},
            [("query.games.0", "not_won_by_two"), ("query.games.2", "tie")],
        ),
    ],
)
def test_an_unfinished_or_impossible_score_gets_422(
    client: Client,
    four: list[Player],
    games: list[str],
    extra: dict[str, Any],
    expected: list[tuple[str, str]],
) -> None:
    response = ask(client, params([four[0]], [four[2]], games=games, **extra))

    assert errors(response) == expected


@pytest.mark.parametrize(
    "game", ["", "11", "11-", "11:7", "11 - 7", "-11-7", "1111-7", "11-7\n", "１１-7"]
)
def test_a_game_that_is_not_two_numbers_gets_422(
    client: Client, four: list[Player], game: str
) -> None:
    response = ask(client, params([four[0]], [four[2]], games=["11-7", game]))

    assert errors(response) == [("query.games.1", "invalid_score")]


def test_too_many_games_get_one_fixed_422(client: Client, four: list[Player]) -> None:
    response = ask(client, params([four[0]], [four[2]], games=["11-7"] * 21))

    assert errors(response) == [("query.games", "too_long")]
    assert "21" not in response.content.decode()


@pytest.mark.parametrize("field", ["format", "match_type", "games"])
def test_a_required_value_left_out_gets_422(
    client: Client, four: list[Player], field: str
) -> None:
    values = params([four[0]], [four[2]])
    del values[field]

    assert errors(ask(client, values)) == [(f"query.{field}", "missing")]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scoring_type", "rally"),
        ("format", "mixed_doubles"),
        ("match_type", "made_up"),
        ("game_target", "12"),
        ("win_by", "3"),
        ("best_of", "2"),
    ],
)
def test_a_value_not_offered_gets_invalid_choice(
    client: Client, four: list[Player], field: str, value: str
) -> None:
    response = ask(client, params([four[0]], [four[2]], **{field: value}))

    assert errors(response) == [(f"query.{field}", "invalid_choice")]


@pytest.mark.parametrize(
    "extra", [{"games": ["9-7"]}, {"format": "doubles"}], ids=["score", "team-size"]
)
def test_a_wrong_request_reads_no_other_player(
    client: Client, four: list[Player], extra: dict[str, Any]
) -> None:
    with CaptureQueriesContext(connection) as queries:
        response = ask(client, params([four[0]], [four[2]], **extra))

    assert response.status_code == 422
    for query in queries.captured_queries:
        assert str(four[2].public_code) not in query["sql"]
        assert "ratings_" not in query["sql"]


# When it cannot answer


@pytest.mark.parametrize(
    "field", ["engine_version", "config_version", "parameter_fingerprint"]
)
def test_a_rating_from_another_engine_gets_503(
    client: Client, four: list[Player], monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    refuse_engine(monkeypatch)
    settle(four[:2], four[2:])
    state = RatingState.objects.get(player=four[3])
    setattr(state, field, "made-up-label")
    state.save()

    response = ask(client, params(four[:2], four[2:]))

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE
    assert "no-store" in response["Cache-Control"]


def _no_row(row: EngineSnapshot) -> None:
    row.parameter_fingerprint = "made-up-fingerprint"


def _empty(row: EngineSnapshot) -> None:
    row.snapshot = {}


def _other_version(row: EngineSnapshot) -> None:
    row.snapshot = {**row.snapshot, "engine_version": "1.0.0"}


def _without_the_players(row: EngineSnapshot) -> None:
    row.snapshot = settled_engine().to_snapshot()


@pytest.mark.parametrize(
    "change", [_no_row, _empty, _other_version, _without_the_players]
)
def test_a_saved_state_that_cannot_answer_gets_503(
    client: Client, four: list[Player], change: Any
) -> None:
    settle(four[:2], four[2:])
    row = EngineSnapshot.objects.get()
    change(row)
    row.save()

    response = ask(client, params(four[:2], four[2:]))

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE


@pytest.mark.django_db(transaction=True)
def test_a_second_simulation_is_refused_at_once(
    four: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One simulation at a time in every web process together: each holds the
    engine's whole state in memory."""
    settle(four[:2], four[2:])
    account = four[0].account
    query = RatingSimulationQuery(**params(four[:2], four[2:]))
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        try:
            with transaction.atomic():
                advisory_lock(simulations.SIMULATION_LOCK_KEY)
                held.set()
                release.wait(timeout=30)
        finally:
            connection.close()

    other = threading.Thread(target=hold)
    other.start()
    try:
        assert held.wait(timeout=30)
        with (
            CaptureQueriesContext(connection) as queries,
            pytest.raises(simulations.SimulationUnavailable),
        ):
            simulations.simulate_score(account, query)
        assert not any("enginesnapshot" in q["sql"] for q in queries.captured_queries)
    finally:
        release.set()
        other.join(timeout=30)

    # Free again, and freed by each simulation when it ends.
    for _ in range(2):
        assert simulations.simulate_score(account, query).outcome == "estimated"


# Sign-in, the switch, and the throttle


def test_a_signed_out_request_gets_401(four: list[Player]) -> None:
    assert ask(Client(), params([four[0]], [four[2]])).status_code == 401


@override_settings(
    RATING_SIMULATIONS_ENABLED=False, API_RATING_SIMULATION_THROTTLE_PER_MINUTE=1
)
@pytest.mark.parametrize("signed", [True, False], ids=["signed-in", "signed-out"])
def test_with_the_switch_off_every_request_gets_the_same_404(
    four: list[Player], signed: bool
) -> None:
    client = signed_in(four[0].account) if signed else Client()

    for values in (
        params([four[0]], [four[2]]),
        {"format": "mixed_doubles"},
        params([four[0]], ("P-1234",)),
        {},
    ):
        with CaptureQueriesContext(connection) as queries:
            response = ask(client, values)
        assert response.status_code == 404
        assert response.json() == NOT_FOUND
        # The session middleware reads the session for every request.
        assert [
            q["sql"]
            for q in queries.captured_queries
            if '"django_session"' not in q["sql"]
        ] == []


@pytest.mark.parametrize(
    "limits",
    [
        {"API_RATING_SIMULATION_THROTTLE_PER_MINUTE": 2},
        {
            "API_RATING_SIMULATION_THROTTLE_PER_MINUTE": 100,
            "API_RATING_SIMULATION_THROTTLE_PER_DAY": 2,
        },
    ],
    ids=["minute", "day"],
)
def test_simulations_have_their_own_throttle(
    client: Client,
    four: list[Player],
    monkeypatch: pytest.MonkeyPatch,
    limits: dict[str, int],
) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: PINNED_NOW))
    values = params([four[0]], [four[2]])

    with override_settings(**limits):
        statuses = [ask(client, values).status_code for _ in range(3)]
        refused = ask(client, values)

        assert statuses == [200, 200, 429]
        assert refused.json()["code"] == "throttled"
        assert "Retry-After" in refused
        # The Account's own budget is untouched, and so is another player's.
        assert client.get("/api/v1/accounts/me").status_code == 200
        another = signed_in(four[2].account)
        assert ask(another, params([four[2]], [four[0]])).status_code == 200


def test_the_date_is_today_in_utc(
    client: Client, four: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    settle(four[:2], four[2:])
    seen: list[date] = []
    simulate = engine_adapter.simulate_change

    def watch(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["today"])
        return simulate(*args, **kwargs)

    monkeypatch.setattr(engine_adapter, "simulate_change", watch)
    ask(client, params(four[:2], four[2:]))

    assert seen == [timezone.now().date()]
