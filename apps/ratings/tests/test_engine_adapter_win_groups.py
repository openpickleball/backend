"""Predictions grouped by the engine, with how often they came true (#735).

``win_prediction_groups`` passes the predictions to the engine and changes
only the form of its answer: the edges become whole percents, and the win
rate becomes the number of wins it came from. Made-up chances only.
"""

import math

import open_engine
import pytest

from apps.ratings.engine_adapter import WinPredictionGroup, win_prediction_groups


def test_each_group_has_whole_percent_edges_the_mean_and_the_wins() -> None:
    groups = win_prediction_groups(
        [(0.25, True), (0.21, False), (0.23, False), (0.9, True), (0.95, True)]
    )

    assert groups == (
        WinPredictionGroup(
            chance_from=20,
            chance_to=30,
            mean_predicted=math.fsum([0.25, 0.21, 0.23]) / 3,
            matches=3,
            wins=1,
        ),
        WinPredictionGroup(
            chance_from=90,
            chance_to=100,
            mean_predicted=math.fsum([0.9, 0.95]) / 2,
            matches=2,
            wins=2,
        ),
    )


def test_every_edge_is_a_whole_multiple_of_ten() -> None:
    """0.3 and 0.7 are not exact floats, and must not become 29 or 70.0."""
    groups = win_prediction_groups([(tenth / 10, True) for tenth in range(11)])

    assert [(group.chance_from, group.chance_to) for group in groups] == [
        (low, low + 10) for low in range(0, 100, 10)
    ]
    for group in groups:
        for value in (group.chance_from, group.chance_to, group.matches, group.wins):
            assert type(value) is int
    # The last group holds a chance of 1.0 as well.
    assert [group.matches for group in groups] == [1] * 9 + [2]


@pytest.mark.parametrize("matches", [1, 3, 7, 49, 199, 1009])
def test_the_wins_are_given_back_exactly(matches: int) -> None:
    for wins in {0, 1, matches // 3, matches // 2, matches - 1, matches}:
        [group] = win_prediction_groups(
            (0.42, number < wins) for number in range(matches)
        )

        assert (group.matches, group.wins) == (matches, wins)


def test_no_prediction_gives_no_group() -> None:
    assert win_prediction_groups([]) == ()


def test_the_engine_refuses_a_chance_that_is_not_one() -> None:
    with pytest.raises(open_engine.EvaluationError):
        win_prediction_groups([(1.5, True)])
