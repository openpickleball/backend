"""What a new player does to the other players in a match (#51).

A new player's rating is uncertain. The engine moves each player by a step
that reads their own uncertainty, never a partner's or an opponent's, so a
result against a new player counts the same as one against an established
player with the same rating: it is neither discounted nor enlarged.
``docs/engine.md``, "New players and their opponents", says so, and an
engine upgrade that changes it fails here. These tests observe the engine
and compute no rating math. Made-up players and matches only.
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
PLAYED_ON = date(2026, 3, 1)

CONFIG = load_config()
# Above the floor, so a match still lowers it and a change to that shows.
ESTABLISHED_RD = CONFIG.rd_min + (CONFIG.rd_max - CONFIG.rd_min) / 10
EARLIER_MATCHES = 20


@dataclass(frozen=True)
class Outcome:
    """One player's reported change and stored rating after the match."""

    delta: float
    rating: float
    rd: float


def _make_established(
    state: open_engine.RatingState, rating_format: open_engine.RatingFormat
) -> None:
    """Give a new player's stored state the record of an established one.

    The engine takes no seed with a chosen record except an imported rating,
    which OPEN never uses, so this sets the stored state. The dates are the
    match's own, so no uncertainty grows from inactivity before it.
    """
    state.rd = ESTABLISHED_RD
    state.rd_as_of = PLAYED_ON
    state.last_played = PLAYED_ON
    state.matches_played = EARLIER_MATCHES
    state.verified_matches_played = EARLIER_MATCHES
    state.opponents = {f"PO{n}": PLAYED_ON for n in range(EARLIER_MATCHES)}
    if rating_format is DOUBLES:
        state.partners = {f"PP{n}": PLAYED_ON for n in range(EARLIER_MATCHES)}


def _engine(
    rating_format: open_engine.RatingFormat,
    *,
    new: tuple[str, ...] = (),
    opponent_rating: float = CONFIG.default_rating,
) -> open_engine.RatingEngine:
    """An engine holding PA and PB, and their opponents PC and PD.

    Every player is established except those named in ``new``.
    """
    engine = open_engine.RatingEngine(CONFIG)
    for code in ("PA", "PB", "PC", "PD"):
        state = engine.seed_provisional_rating(code, rating_format)
        if code in ("PC", "PD"):
            state.rating = opponent_rating
        if code not in new:
            _make_established(state, rating_format)
    return engine


def _play(
    rating_format: open_engine.RatingFormat,
    game: tuple[int, int],
    *,
    new: tuple[str, ...] = (),
    opponent_rating: float = CONFIG.default_rating,
) -> dict[str, Outcome]:
    """Record one match, PA's side first, and return each player's outcome."""
    engine = _engine(rating_format, new=new, opponent_rating=opponent_rating)
    doubles = rating_format is DOUBLES
    team_a = ("PA", "PB") if doubles else ("PA",)
    team_b = ("PC", "PD") if doubles else ("PC",)
    result = engine.record(
        open_engine.Match(
            match_id="M1",
            team_a=team_a,
            team_b=team_b,
            games=(game,),
            played_on=PLAYED_ON,
            rating_format=rating_format,
        )
    )
    outcomes = {}
    for code in team_a + team_b:
        state = engine.state(code, rating_format)
        outcomes[code] = Outcome(result.deltas[code], state.rating, state.rd)
    return outcomes


@pytest.mark.parametrize(
    "rating_format", [SINGLES, DOUBLES], ids=["singles", "doubles"]
)
def test_the_engine_calls_only_the_players_with_a_record_established(
    rating_format: open_engine.RatingFormat,
) -> None:
    engine = _engine(rating_format, new=("PC",))

    assert engine.player_summary("PA", rating_format, PLAYED_ON).established is True
    assert engine.player_summary("PC", rating_format, PLAYED_ON).established is False


@pytest.mark.parametrize("game", [WIN, LOSS], ids=["win", "loss"])
@pytest.mark.parametrize(
    "rating_format", [SINGLES, DOUBLES], ids=["singles", "doubles"]
)
def test_a_new_opponent_does_not_change_an_established_players_step(
    rating_format: open_engine.RatingFormat, game: tuple[int, int]
) -> None:
    against_new = _play(rating_format, game, new=("PC", "PD"))
    against_established = _play(rating_format, game)

    assert against_new["PA"] == against_established["PA"]
    assert against_new["PA"].delta != 0
    assert against_new["PA"].rd < ESTABLISHED_RD
    # The opponent's uncertainty did take effect: on the opponent.
    assert abs(against_new["PC"].delta) > abs(against_established["PC"].delta)


@pytest.mark.parametrize("game", [WIN, LOSS], ids=["win", "loss"])
def test_a_new_partner_does_not_change_an_established_players_step(
    game: tuple[int, int],
) -> None:
    with_new = _play(DOUBLES, game, new=("PB",))
    with_established = _play(DOUBLES, game)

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
