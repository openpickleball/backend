"""How a stored rating is shown as text (#58, #96).

The rating card and the rating change email share these, so a player
sees the same number and word in both. Nothing is computed (hard rule
2): a stored value is only formatted. Made-up data only.
"""

import pytest

from apps.ratings.display import LEVEL_WORDS, two_decimals
from apps.ratings.reliability import ReliabilityLevel


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (3.5, "3.50"),
        (3.421, "3.42"),
        # An exact tie goes up, as toFixed(2) in the app does.
        (3.125, "3.13"),
        # Stored as slightly less than 4.005.
        (4.005, "4.00"),
    ],
)
def test_a_rating_shows_two_decimals(value: float, shown: str) -> None:
    assert two_decimals(value) == shown


def test_every_reliability_level_has_its_word() -> None:
    assert {str(level): word for level, word in LEVEL_WORDS.items()} == {
        "new": "New",
        "building": "Building",
        "reliable": "Reliable",
    }
    assert set(LEVEL_WORDS) == set(ReliabilityLevel)
