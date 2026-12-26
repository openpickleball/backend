"""A made-up score's change from the engine (#736, ADR 0160).

``simulate_change`` loads a stored engine snapshot into a new engine, records
the made-up match on that copy, and returns only one player's change: exactly
what the same real match then gives. Made-up players and matches only.
"""

import json
from collections.abc import Sequence
from datetime import date, timedelta
from itertools import pairwise
from typing import Any

import open_engine
import pytest

from apps.ratings.engine_adapter import (
    EngineMappingError,
    SimulatedChange,
    SimulationStateError,
    simulate_change,
)
from apps.ratings.tests.test_rating_simulation_engine import (
    CONFIG,
    FAVORITES,
    TODAY,
    UNDERDOGS,
    engine_match,
    settled_engine,
)


def _simulate(snapshot: Any, **overrides: Any) -> SimulatedChange:
    values: dict[str, Any] = {
        "player": "PA",
        "team": FAVORITES,
        "opponents": UNDERDOGS,
        "games": ((11, 7),),
        "match_type": "league",
        "scoring_type": "side_out",
        "game_target": 11,
        "win_by": 2,
        "best_of": 1,
        "today": TODAY,
    }
    values.update(overrides)
    rating_format = values.pop(
        "rating_format", "singles" if len(values["team"]) == 1 else "doubles"
    )
    return simulate_change(snapshot, rating_format, **values)


@pytest.mark.parametrize(
    ("team", "opponents"),
    [(FAVORITES, UNDERDOGS), (("PA",), ("PC",))],
    ids=["doubles", "singles"],
)
def test_the_change_is_the_one_the_real_match_makes(
    team: tuple[str, ...], opponents: tuple[str, ...]
) -> None:
    engine = settled_engine(team, opponents)
    snapshot = engine.to_snapshot()
    before = json.dumps(snapshot)

    mine = _simulate(snapshot, team=team, opponents=opponents)
    theirs = _simulate(
        snapshot, player="PC", team=opponents, opponents=team, games=((7, 11),)
    )

    assert json.dumps(snapshot) == before
    real = engine.record(engine_match("real", team, opponents, (11, 7)))
    assert mine == SimulatedChange(change=real.deltas["PA"], reason=None)
    assert theirs == SimulatedChange(change=real.deltas["PC"], reason=None)
    assert type(mine.change) is float
    assert mine.change != 0


def test_the_order_of_the_codes_does_not_matter() -> None:
    snapshot = settled_engine().to_snapshot()

    assert _simulate(snapshot) == _simulate(
        snapshot, team=FAVORITES[::-1], opponents=UNDERDOGS[::-1]
    )


def test_every_game_and_the_game_format_reach_the_engine() -> None:
    engine = settled_engine()
    games = ((15, 9), (12, 15), (15, 14))
    change = _simulate(
        engine.to_snapshot(), games=games, game_target=15, win_by=1, best_of=3
    ).change

    real = engine.record(
        open_engine.Match(
            match_id="real",
            team_a=FAVORITES,
            team_b=UNDERDOGS,
            games=games,
            played_on=TODAY,
            rating_format=open_engine.RatingFormat.DOUBLES,
            match_type=open_engine.MatchType.LEAGUE,
            best_of=3,
            game_format=open_engine.GameFormat(
                scoring=open_engine.ScoringType.SIDE_OUT, points_to=15, win_by=1
            ),
        )
    )

    assert change == real.deltas["PA"]


def test_each_match_type_has_its_own_size() -> None:
    snapshot = settled_engine().to_snapshot()

    sizes = [
        abs(_simulate(snapshot, match_type=match_type).change or 0)
        for match_type in ("tournament", "league", "rec_verified", "self_reported")
    ]

    # Self-reported counts: both teams are taken to have confirmed it.
    assert all(earlier > later > 0 for earlier, later in pairwise(sizes))


def test_over_the_repeat_limit_there_is_no_change_but_a_reason() -> None:
    engine = settled_engine()
    for number in range(CONFIG.self_reported_max_repeats):
        engine.record(
            engine_match(
                f"repeat-{number}",
                FAVORITES,
                UNDERDOGS,
                (11, 9),
                match_type=open_engine.MatchType.SELF_REPORTED,
            )
        )
    snapshot = engine.to_snapshot()

    assert _simulate(snapshot, match_type="self_reported") == SimulatedChange(
        change=None, reason="self_reported_repeat_limit"
    )
    assert _simulate(snapshot, match_type="league").change is not None


@pytest.mark.parametrize("last_player", ["PA", "PD"])
def test_the_date_is_a_players_last_match_when_that_is_later(last_player: str) -> None:
    """A last match can be dated after today in UTC. The engine then gives what
    a match on that date would, and says nothing about the date."""
    later = TODAY + timedelta(days=40)
    engine = settled_engine()
    engine.record(
        engine_match(
            "later", (last_player, "PE"), ("PF", "PG"), (11, 5), played_on=later
        )
    )
    snapshot = engine.to_snapshot()

    simulated = _simulate(snapshot, today=TODAY)

    assert simulated == _simulate(snapshot, today=later)
    real = engine.record(
        engine_match("real", FAVORITES, UNDERDOGS, (11, 7), played_on=later)
    )
    assert simulated.change == real.deltas["PA"]


def test_today_is_used_when_it_is_later_than_every_last_match() -> None:
    engine = settled_engine()
    snapshot = engine.to_snapshot()
    much_later = TODAY + timedelta(days=200)

    simulated = _simulate(snapshot, today=much_later)

    real = engine.record(
        engine_match("real", FAVORITES, UNDERDOGS, (11, 7), played_on=much_later)
    )
    assert simulated.change == real.deltas["PA"]
    assert simulated != _simulate(snapshot, today=TODAY)


# A state it cannot answer from


def _other_version(snapshot: dict[str, object]) -> dict[str, object]:
    return {**snapshot, "engine_version": "1.0.0"}


def _broken(snapshot: dict[str, object]) -> dict[str, object]:
    return {"made_up": "PA"}


@pytest.mark.parametrize("change", [_other_version, _broken])
def test_a_snapshot_the_engine_refuses_raises_fixed_text(change: Any) -> None:
    snapshot = change(settled_engine().to_snapshot())

    with pytest.raises(SimulationStateError) as raised:
        _simulate(snapshot)

    assert str(raised.value) == SimulationStateError.message
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


@pytest.mark.parametrize(
    ("team", "opponents"),
    [
        # Not in the snapshot at all.
        (("PA", "PX"), UNDERDOGS),
        # In it, with no singles state.
        (("PA",), ("PC",)),
    ],
    ids=["unknown-player", "no-state-in-the-format"],
)
def test_a_player_without_a_stored_state_raises(
    team: Sequence[str], opponents: Sequence[str]
) -> None:
    """The engine would quietly use a new player's state."""
    snapshot = settled_engine().to_snapshot()

    with pytest.raises(SimulationStateError) as raised:
        _simulate(snapshot, team=team, opponents=opponents)

    assert str(raised.value) == SimulationStateError.message


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rating_format", "mixed"),
        ("match_type", "made_up"),
        ("scoring_type", "made_up"),
        ("game_target", 12),
        ("win_by", 3),
        ("best_of", 2),
    ],
)
def test_a_value_with_no_engine_value_raises(field: str, value: object) -> None:
    with pytest.raises(EngineMappingError):
        _simulate(settled_engine().to_snapshot(), **{field: value})


def test_a_state_with_no_last_match_leaves_today_as_the_date() -> None:
    engine = open_engine.RatingEngine(CONFIG)
    for code in ("PA", "PC"):
        engine.seed_provisional_rating(code, open_engine.RatingFormat.SINGLES)

    simulated = _simulate(
        engine.to_snapshot(),
        team=("PA",),
        opponents=("PC",),
        today=date(2026, 5, 1),
    )

    assert simulated.change is not None
