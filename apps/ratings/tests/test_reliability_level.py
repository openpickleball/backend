"""The reliability level label (issue #488, ADR 0110)."""

import pytest

from apps.ratings.reliability import (
    BUILDING_FROM,
    RELIABLE_FROM,
    ReliabilityLevel,
    reliability_level,
)


def test_levels_and_boundaries() -> None:
    assert [level.value for level in ReliabilityLevel] == [
        "new",
        "building",
        "reliable",
    ]
    assert BUILDING_FROM == 30.0
    assert RELIABLE_FROM == 60.0


@pytest.mark.parametrize(
    ("reliability", "established", "expected"),
    [
        (0.0, False, ReliabilityLevel.NEW),
        (29.999, False, ReliabilityLevel.NEW),
        (29.999, True, ReliabilityLevel.NEW),
        (30.0, False, ReliabilityLevel.BUILDING),
        (59.6, False, ReliabilityLevel.BUILDING),
        (59.6, True, ReliabilityLevel.BUILDING),
        (59.999, True, ReliabilityLevel.BUILDING),
        (60.0, False, ReliabilityLevel.BUILDING),
        (60.0, True, ReliabilityLevel.RELIABLE),
        (100.0, False, ReliabilityLevel.BUILDING),
        (100.0, True, ReliabilityLevel.RELIABLE),
    ],
)
def test_reliability_level(
    reliability: float, established: bool, expected: ReliabilityLevel
) -> None:
    assert reliability_level(reliability, established=established) is expected
