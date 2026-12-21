"""What an uncertain rating does to the other players in a match (#51).

A new player's rating is uncertain. The engine moves each player by a step
that reads their own uncertainty, never a partner's or an opponent's, so a
result against a new player counts in full: it is neither reduced nor
enlarged. ``docs/engine.md``, "New players and their opponents", says so,
and an engine upgrade that changes it fails here. These tests observe the
engine and compute no rating math. Made-up players and matches only.
"""

from dataclasses import dataclass
from datetime import date

import open_engine
import pytest

from apps.ratings.engine_adapter import load_config

SINGLES = open_engine.RatingFormat.SINGLES
DOUBLES = open_engine.RatingFormat.DOUBLES
WIN = (11, 4)
LOSS = (4, 11)

CONFIG = load_config()
NEW_RD = CONFIG.new_player_rd
# Above the floor, so a match still lowers it and a change to that shows.
ESTABLISHED_RD = CONFIG.rd_min + (CONFIG.rd_max - CONFIG.rd_min) / 10


@dataclass(frozen=True)
class Outcome:
    """One player's reported change and stored rating after the match."""

    delta: float
    rating: float
    rd: float


def _play(
    rating_format: open_engine.RatingFormat,
    game: tuple[int, int],
    *,
    partner_rd: float = ESTABLISHED_RD,
    opponent_rd: float = ESTABLISHED_RD,
    opponent_rating: float = CONFIG.default_rating,
) -> dict[str, Outcome]:
    """Record one match for the established player PA and return every outcome.

    The engine takes no seed with a chosen uncertainty except an imported
    rating, which OPEN never uses, so this sets it on the stored state.
    """
    engine = open_engine.RatingEngine(CONFIG)
    doubles = rating_format is DOUBLES
    team_a = ("PA", "PB") if doubles else ("PA",)
    team_b = ("PC", "PD") if doubles else ("PC",)
    starts = {
        "PA": (CONFIG.default_rating, ESTABLISHED_RD),
        "PB": (CONFIG.default_rating, partner_rd),
        "PC": (opponent_rating, opponent_rd),
        "PD": (opponent_rating, opponent_rd),
    }
    for code in team_a + team_b:
        state = engine.seed_provisional_rating(code, rating_format)
        state.rating, state.rd = starts[code]
    result = engine.record(
        open_engine.Match(
            match_id="M1",
            team_a=team_a,
            team_b=team_b,
            games=(game,),
            played_on=date(2026, 3, 1),
            rating_format=rating_format,
        )
    )
    outcomes = {}
    for code in team_a + team_b:
        state = engine.state(code, rating_format)
        outcomes[code] = Outcome(result.deltas[code], state.rating, state.rd)
    return outcomes


@pytest.mark.parametrize("game", [WIN, LOSS], ids=["win", "loss"])
@pytest.mark.parametrize(
    "rating_format", [SINGLES, DOUBLES], ids=["singles", "doubles"]
)
def test_a_new_opponent_does_not_change_an_established_players_step(
    rating_format: open_engine.RatingFormat, game: tuple[int, int]
) -> None:
    against_new = _play(rating_format, game, opponent_rd=NEW_RD)
    against_established = _play(rating_format, game, opponent_rd=ESTABLISHED_RD)

    assert against_new["PA"] == against_established["PA"]
    assert against_new["PA"].delta != 0
    assert against_new["PA"].rd < ESTABLISHED_RD
    # The opponent's uncertainty did take effect: on the opponent.
    assert abs(against_new["PC"].delta) > abs(against_established["PC"].delta)


@pytest.mark.parametrize("game", [WIN, LOSS], ids=["win", "loss"])
def test_a_new_partner_does_not_change_an_established_players_step(
    game: tuple[int, int],
) -> None:
    with_new = _play(DOUBLES, game, partner_rd=NEW_RD)
    with_established = _play(DOUBLES, game, partner_rd=ESTABLISHED_RD)

    assert with_new["PA"] == with_established["PA"]
    assert with_new["PA"].delta != 0
    assert abs(with_new["PB"].delta) > abs(with_established["PB"].delta)


@pytest.mark.parametrize(
    "rating_format", [SINGLES, DOUBLES], ids=["singles", "doubles"]
)
def test_an_opponents_rating_does_change_the_step(
    rating_format: open_engine.RatingFormat,
) -> None:
    against_equal = _play(rating_format, WIN)
    against_stronger = _play(
        rating_format, WIN, opponent_rating=CONFIG.default_rating + 1
    )

    assert against_stronger["PA"].delta > against_equal["PA"].delta
