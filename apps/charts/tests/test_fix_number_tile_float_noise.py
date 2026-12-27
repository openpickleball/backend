"""Two numbers that read the same have not changed (#805)."""

import pytest

from apps.charts.components import NumberTile, Unit


@pytest.mark.parametrize(
    ("unit", "value", "previous", "text"),
    [
        (Unit.PERCENT, 0.1 + 0.2, 0.3, "No change from 0.3% in the day before"),
        (Unit.PERCENT, 0.3, 0.1 + 0.2, "No change from 0.3% in the day before"),
        (Unit.SECONDS, 1.2000001, 1.2, "No change from 1.2 s in the day before"),
        (Unit.COUNT, 0.1 + 0.2, 0.3, "No change from 0.3 in the day before"),
    ],
)
def test_noise_too_small_to_show_is_no_change(
    unit: Unit, value: float, previous: float, text: str
) -> None:
    tile = NumberTile("n", "N", unit, value, previous, "the day before")
    assert tile.change_text == text
