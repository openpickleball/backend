"""``is_adult``: 18 or older on the age limit date (#539, ADR 0017)."""

from datetime import date

import pytest

from apps.players.age import is_adult


@pytest.mark.parametrize(
    ("on", "adult"),
    [
        # Born 30 April 2012: 17 years and 11 months, then 18.
        (date(2030, 3, 31), False),
        (date(2030, 4, 29), False),
        (date(2030, 4, 30), True),
        (date(2031, 1, 1), True),
    ],
)
def test_adult_flips_on_the_birth_months_last_day(on: date, adult: bool) -> None:
    assert is_adult(2012, 4, on) is adult


def test_a_future_birth_month_is_not_adult() -> None:
    assert not is_adult(2040, 1, date(2026, 11, 17))
