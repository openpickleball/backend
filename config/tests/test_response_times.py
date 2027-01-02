"""Response times are counted in fixed ranges, and p50 and p95 are worked out
from them (#820, ADR 0165, OD30). Made-up data only."""

import pytest

from config import response_times


def test_od30_the_ranges_are_fixed() -> None:
    assert response_times.LABELS == (
        "to_50ms",
        "to_100ms",
        "to_200ms",
        "to_400ms",
        "to_800ms",
        "to_1500ms",
        "to_3000ms",
        "to_6000ms",
        "to_12000ms",
        "to_25000ms",
        "over_25000ms",
    )


@pytest.mark.parametrize(
    ("seconds", "label"),
    [
        (0.0, "to_50ms"),
        (0.05, "to_50ms"),
        (0.051, "to_100ms"),
        (0.35, "to_400ms"),
        (25.0, "to_25000ms"),
        (25.01, "over_25000ms"),
        (900.0, "over_25000ms"),
    ],
)
def test_a_time_falls_in_one_range(seconds: float, label: str) -> None:
    assert response_times.label_for(seconds) == label


@pytest.mark.parametrize(
    ("counts", "share", "seconds"),
    [
        # Ten calls spread evenly over 100 to 200 ms.
        ({"to_200ms": 10}, 0.5, 0.15),
        ({"to_200ms": 10}, 0.95, 0.195),
        ({"to_50ms": 4}, 0.5, 0.025),
        # The 10th of 20 calls is the last one of the first range.
        ({"to_50ms": 10, "to_800ms": 10}, 0.5, 0.05),
        ({"to_50ms": 10, "to_800ms": 10}, 0.95, 0.76),
        ({"to_50ms": 90, "to_100ms": 0, "to_3000ms": 10}, 0.95, 2.25),
        # The last range has no end, so its start is all that is known.
        ({"over_25000ms": 3}, 0.5, 25.0),
        ({"to_50ms": 1, "over_25000ms": 9}, 0.95, 25.0),
    ],
)
def test_od30_a_percentile_is_worked_out_inside_its_range(
    counts: dict[str, float], share: float, seconds: float
) -> None:
    assert response_times.percentile(counts, share) == pytest.approx(seconds)


@pytest.mark.parametrize("counts", [{}, {"to_50ms": 0, "over_25000ms": 0}])
def test_without_calls_there_is_no_percentile(counts: dict[str, float]) -> None:
    assert response_times.percentile(counts, 0.5) is None
    assert response_times.percentile_at_most(counts, 0.5) is None


@pytest.mark.parametrize(
    ("counts", "share", "seconds"),
    [
        ({"to_200ms": 1}, 0.5, 0.2),
        ({"to_200ms": 1}, 0.95, 0.2),
        ({"to_50ms": 10, "to_800ms": 10}, 0.5, 0.05),
        ({"to_50ms": 9, "to_800ms": 10}, 0.5, 0.8),
        ({"to_50ms": 10, "to_800ms": 10}, 0.95, 0.8),
        ({"to_50ms": 95, "to_3000ms": 5}, 0.95, 0.05),
        # The last range has no end.
        ({"over_25000ms": 3}, 0.5, 25.0),
    ],
)
def test_od32_the_end_of_the_range_tells_no_number_of_calls(
    counts: dict[str, float], share: float, seconds: float
) -> None:
    for factor in (1, 7):
        more = {label: factor * count for label, count in counts.items()}
        assert response_times.percentile_at_most(more, share) == seconds


# Other ranges (#812)

BOUNDS = (1000, 10_000)


def test_other_bounds_have_their_own_labels() -> None:
    assert response_times.labels(BOUNDS) == ("to_1000ms", "to_10000ms", "over_10000ms")
    assert response_times.labels(response_times.BOUNDS) == response_times.LABELS


@pytest.mark.parametrize(
    ("seconds", "label"),
    [(0.0, "to_1000ms"), (1.0, "to_1000ms"), (1.1, "to_10000ms"), (11, "over_10000ms")],
)
def test_a_time_falls_in_one_of_the_other_ranges(seconds: float, label: str) -> None:
    assert response_times.label_for(seconds, BOUNDS) == label


def test_od30_percentiles_are_worked_out_in_other_ranges() -> None:
    counts = {"to_1000ms": 5, "to_10000ms": 5}

    assert response_times.percentile(counts, 0.5, BOUNDS) == pytest.approx(1)
    assert response_times.percentile(counts, 0.75, BOUNDS) == pytest.approx(5.5)
    assert response_times.percentile_at_most(counts, 0.75, BOUNDS) == 10
    assert response_times.percentile({"over_10000ms": 1}, 0.5, BOUNDS) == 10
