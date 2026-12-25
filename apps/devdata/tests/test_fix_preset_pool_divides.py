"""An Insights preset's pool fills every match of each round it plays (#727).

A pool that did not divide by the players a round's matches need would
leave the same few players out of every round without a word.
"""

import pytest

from apps.devdata.insights import _Preset


def _preset(adults: int, *, doubles_rounds: int, singles_rounds: int) -> _Preset:
    return _Preset(
        adults=adults,
        minors=0,
        opted_out=0,
        deleted=0,
        doubles_rounds=doubles_rounds,
        singles_rounds=singles_rounds,
        days=30,
        uncounted=False,
    )


def test_refuses_a_pool_that_leaves_doubles_players_out() -> None:
    with pytest.raises(ValueError, match="divide"):
        _preset(6, doubles_rounds=1, singles_rounds=0)


def test_refuses_a_pool_that_leaves_a_singles_player_out() -> None:
    with pytest.raises(ValueError, match="divide"):
        _preset(5, doubles_rounds=0, singles_rounds=1)


def test_accepts_any_pool_without_rounds_of_a_format() -> None:
    assert _preset(6, doubles_rounds=0, singles_rounds=1).players == 6
    assert _preset(5, doubles_rounds=0, singles_rounds=0).players == 5
