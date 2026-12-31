"""A player's own estimate of their rating, given at sign-up (issue #862).

An optional answer to one question, kept only to compare it later with the
scores of real matches (ADR 0150). It is never a seed: nothing that rates,
ranks, or replays reads it. Only the player sees it, with one exception: the
maintainer's private evaluation export for scoring (ADR 0157). This module is
the one parser of the answer, for the sign-up form, the Player create
endpoint, and the session's sign-up hold. Messages are fixed text, never the
value.
"""

import math
import re
from decimal import Decimal

from django.core.exceptions import ValidationError

ESTIMATED_RATING_MIN = Decimal("2.00")
ESTIMATED_RATING_MAX = Decimal("8.00")
NUMBER_MESSAGE = (
    f"Enter a number from {ESTIMATED_RATING_MIN} to {ESTIMATED_RATING_MAX}."
)
DECIMALS_MESSAGE = "Enter at most two decimal places."
# After the Player exists, the player may remove the estimate, never set or
# change it.
REMOVE_ONLY_MESSAGE = "Your estimated rating can't be changed, only removed."

_TWO_PLACES = Decimal("0.01")
_MAX_TEXT_LENGTH = 32
# ASCII digits only, with digits on both sides of a decimal point.
_PLAIN_DECIMAL = re.compile(r"-?[0-9]+(\.[0-9]+)?")


def parse_estimated_rating(value: object) -> Decimal | None:
    """The estimate a JSON value gives, or None for no answer.

    None, ``""``, and blanks are no answer. A JSON number or a plain
    decimal in text from 2.00 to 8.00 with at most two decimals is one,
    returned with two decimals. Anything else raises ``ValidationError``:
    ``invalid`` for what is not a number, ``min_value`` or ``max_value``
    out of range, then ``max_decimal_places``.

    Text is read exactly. A JSON number is read as the nearest float,
    since Python's JSON decoder has already made it one, so digits past a
    float's precision and trailing zeros are gone before this sees it. A
    client that wants the value read as typed sends text. Nothing here
    rounds a value further.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return _parse_text(value)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _not_a_number()
    if isinstance(value, float) and not math.isfinite(value):
        raise _not_a_number()
    # Before any text conversion: Python refuses to write out a huge int.
    _check_range(value)
    return _two_decimals(Decimal(str(value)))


def _parse_text(value: str) -> Decimal | None:
    if len(value) > _MAX_TEXT_LENGTH:
        raise _not_a_number()
    text = value.strip()
    if not text:
        return None
    if not _PLAIN_DECIMAL.fullmatch(text):
        raise _not_a_number()
    number = Decimal(text)
    _check_range(number)
    return _two_decimals(number)


def _not_a_number() -> ValidationError:
    return ValidationError(NUMBER_MESSAGE, code="invalid")


def _check_range(number: float | Decimal) -> None:
    if number < ESTIMATED_RATING_MIN:
        raise ValidationError(NUMBER_MESSAGE, code="min_value")
    if number > ESTIMATED_RATING_MAX:
        raise ValidationError(NUMBER_MESSAGE, code="max_value")


def _two_decimals(number: Decimal) -> Decimal:
    exponent = number.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise ValidationError(DECIMALS_MESSAGE, code="max_decimal_places")
    return number.quantize(_TWO_PLACES)


def format_estimated_rating(value: Decimal | None) -> str | None:
    """The estimate as text with two decimals, or None without one."""
    return None if value is None else f"{value:.2f}"
