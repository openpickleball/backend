"""How a rating is written as text, wherever the backend shows one.

The rating card (``apps.embed``) and the rating change email (#58)
use these, so both show the same number and word as the OPEN app. Pass the
shown rating (``apps.ratings.shown``, ADR 0170). They only format it: nothing
here computes a rating (hard rule 2).
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from apps.ratings.reliability import ReliabilityLevel

LEVEL_WORDS: Final = {
    ReliabilityLevel.NEW: "New",
    ReliabilityLevel.BUILDING: "Building",
    ReliabilityLevel.RELIABLE: "Reliable",
}


def two_decimals(value: float) -> str:
    """``value`` as the app's ``toFixed(2)`` shows it: an exact tie goes up.

    Decimal takes the float's exact value, as ``toFixed`` does. Never pass it
    ``str(value)``: 4.005 is stored as slightly less, and shows as 4.00.
    """
    return str(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
