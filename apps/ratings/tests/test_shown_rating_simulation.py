"""A tried score's change is that of the shown ratings (#863, ADR 0170).

The engine gives the caller's real rating before and after, and nothing
about anyone else. The change sent is worked out from the two by the loaded
parameter set. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import open_engine
import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import engine_adapter
from apps.ratings.display import two_decimals
from apps.ratings.engine_adapter import SimulatedChange, simulate_change
from apps.ratings.schemas import SIMULATION_LOWERING_WIN, SIMULATION_LOWERING_WIN_LITTLE
from apps.ratings.tests.test_match_prediction_api import live_state, signed_in
from apps.ratings.tests.test_rating_simulation_api import ask, params, store_snapshot
from apps.ratings.tests.test_rating_simulation_engine import engine_match

SINGLES = open_engine.RatingFormat.SINGLES


@pytest.fixture(autouse=True)
def _clear_cache_and_load_v2(settings: Any) -> Iterator[None]:
    settings.OPEN_ENGINE_PARAMETER_SET = "v2"
    cache.clear()
    yield
    cache.clear()


def _engine(loser: str, winner: str, day: date) -> open_engine.RatingEngine:
    """Set ``v2`` after ``loser`` lost every match up to the day before."""
    return open_engine.replay(
        [
            engine_match(
                f"M{number}",
                (loser,),
                (winner,),
                (number % 3, 11),
                played_on=day - timedelta(days=30 - number),
            )
            for number in range(30)
        ],
        cfg=open_engine.Config.published("v2"),
        as_of=day,
    )


def _shown(engine: open_engine.RatingEngine, code: str) -> float:
    """The rating of ``code`` as people see it, at two decimals."""
    real = engine.player_summary(code, SINGLES).rating
    return float(two_decimals(open_engine.shown_rating(real)))


@pytest.mark.parametrize("params_version", ["v1", "v2"])
def test_the_adapter_gives_the_callers_ratings_as_they_are_stored(
    settings: Any, params_version: str
) -> None:
    settings.OPEN_ENGINE_PARAMETER_SET = params_version
    day = date(2026, 6, 1)
    engine = open_engine.replay(
        [engine_match("M1", ("PA",), ("PB",), (3, 11), played_on=day)],
        cfg=open_engine.Config.published(params_version),
        as_of=day,
    )
    snapshot = engine.to_snapshot()
    before = engine.player_summary("PA", SINGLES).rating

    found = simulate_change(
        snapshot,
        "singles",
        player="PA",
        team=("PA",),
        opponents=("PB",),
        games=((11, 7),),
        match_type="league",
        scoring_type="side_out",
        game_target=11,
        win_by=2,
        best_of=1,
        today=day,
    )

    engine.record(engine_match("real", ("PA",), ("PB",), (11, 7), played_on=day))
    assert found.rating_before == before
    assert found.rating_after == engine.player_summary("PA", SINGLES).rating
    assert found.rating_after != before


def test_a_match_that_does_not_count_has_no_ratings() -> None:
    found = SimulatedChange(change=None, reason="made_up")
    assert (found.rating_before, found.rating_after) == (None, None)


@pytest.fixture
def me(db: None) -> Player:
    player: Player = PlayerFactory.create()
    return player


@pytest.mark.parametrize("score", ["11-9", "2-11"])
def test_the_change_is_that_of_the_two_shown_ratings(me: Player, score: str) -> None:
    rival = PlayerFactory.create()
    mine, theirs = str(me.public_code), str(rival.public_code)
    today = timezone.now().date()
    engine = _engine(mine, theirs, today)
    store_snapshot(engine)
    for player in (me, rival):
        live_state(player, RatingFormat.SINGLES, params_version="v2")
    before = _shown(engine, mine)
    assert engine.player_summary(mine, SINGLES).rating < 2.0

    body = ask(signed_in(me.account), params([me], [rival], games=[score])).json()

    ours, others = (int(points) for points in score.split("-"))
    result = engine.record(
        engine_match("real", (mine,), (theirs,), (ours, others), played_on=today)
    )
    after = _shown(engine, mine)
    assert body["outcome"] == "estimated"
    assert body["change"] == round(after - before, 2)
    assert body["change"] != result.deltas[mine]


@pytest.mark.parametrize(
    ("before", "after", "change", "text"),
    [
        # A real change that is too small to see still lowers the rating.
        (1.5, 1.48, 0.0, SIMULATION_LOWERING_WIN_LITTLE),
        (2.04, 1.95, -0.03, SIMULATION_LOWERING_WIN),
        (1.48, 1.5, 0.0, None),
    ],
)
def test_the_words_for_a_win_go_by_the_real_change(
    me: Player,
    monkeypatch: pytest.MonkeyPatch,
    before: float,
    after: float,
    change: float,
    text: str | None,
) -> None:
    rival = PlayerFactory.create()
    today = timezone.now().date()
    store_snapshot(_engine(str(me.public_code), str(rival.public_code), today))
    for player in (me, rival):
        live_state(player, RatingFormat.SINGLES, params_version="v2")
    monkeypatch.setattr(
        engine_adapter,
        "simulate_change",
        lambda *args, **kwargs: SimulatedChange(
            change=after - before,
            reason=None,
            rating_before=before,
            rating_after=after,
        ),
    )

    body = ask(signed_in(me.account), params([me], [rival])).json()

    assert (body["change"], body["explanation"]) == (change, text)


def test_the_new_words_say_how_little() -> None:
    assert SIMULATION_LOWERING_WIN_LITTLE == (
        "Your rating follows the share of points you win. You were expected to "
        "win a larger share, so this win would lower it by less than 0.01."
    )
