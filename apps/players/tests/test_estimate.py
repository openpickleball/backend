"""The one parser of a player's own estimated rating (issue #862).

Every accepted and refused form, with fixed messages that never repeat the
value. Made-up data only.
"""

import json
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.players.estimate import (
    DECIMALS_MESSAGE,
    NUMBER_MESSAGE,
    format_estimated_rating,
    parse_estimated_rating,
)


@pytest.mark.parametrize("value", [None, "", " ", " \t\n "])
def test_nothing_given_is_no_estimate(value: object) -> None:
    assert parse_estimated_rating(value) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (2, "2.00"),
        (3, "3.00"),
        (8, "8.00"),
        (3.5, "3.50"),
        (3.25, "3.25"),
        (4.1, "4.10"),
        (2.0, "2.00"),
        (8.0, "8.00"),
        ("3", "3.00"),
        ("3.5", "3.50"),
        ("2.00", "2.00"),
        ("8.00", "8.00"),
        (" 3.50 ", "3.50"),
    ],
)
def test_a_plain_number_in_range_is_kept_exactly(value: object, expected: str) -> None:
    parsed = parse_estimated_rating(value)

    assert parsed == Decimal(expected)
    assert str(parsed) == expected


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        [],
        [3],
        {},
        {"rating": 3},
        float("nan"),
        float("inf"),
        float("-inf"),
        "abc",
        "NaN",
        "Infinity",
        "3e0",
        "3E0",
        "3,5",
        "3_5",
        "+3",
        "3.",
        ".5",
        "3.5.1",
        "3 5",
        "\u0663",
        "\uff13",
        "3\x00",
        "\ud800",
        "3." + "0" * 31,
        " " * 33,
    ],
)
def test_anything_else_is_not_a_number(value: object) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_estimated_rating(value)

    assert caught.value.code == "invalid"
    assert caught.value.messages == [NUMBER_MESSAGE]


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (1, "min_value"),
        (0, "min_value"),
        (-3, "min_value"),
        (1.99, "min_value"),
        (1.999, "min_value"),
        ("1.99", "min_value"),
        ("-3", "min_value"),
        (9, "max_value"),
        (8.01, "max_value"),
        (8.001, "max_value"),
        ("8.001", "max_value"),
        (1e300, "max_value"),
        # Too many digits for Python to write out, so for a test id too.
        pytest.param(10**5000, "max_value", id="huge"),
        pytest.param(-(10**5000), "min_value", id="huge-negative"),
    ],
)
def test_a_number_out_of_range_is_refused(value: object, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_estimated_rating(value)

    assert caught.value.code == code
    assert caught.value.messages == [NUMBER_MESSAGE]


@pytest.mark.parametrize("value", [3.333, "3.333", "3.250", 2.001, "7.999"])
def test_more_than_two_decimals_are_refused_never_rounded(value: object) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_estimated_rating(value)

    assert caught.value.code == "max_decimal_places"
    assert caught.value.messages == [DECIMALS_MESSAGE]


@pytest.mark.parametrize(
    ("number", "read"), [("8.0000000000000001", "8.00"), ("3.250", "3.25")]
)
def test_a_json_number_is_read_as_the_nearest_float_and_text_exactly(
    number: str, read: str
) -> None:
    assert parse_estimated_rating(json.loads(number)) == Decimal(read)
    with pytest.raises(ValidationError):
        parse_estimated_rating(json.loads(f'"{number}"'))


def test_the_messages_are_fixed() -> None:
    assert NUMBER_MESSAGE == "Enter a number from 2.00 to 8.00."
    assert DECIMALS_MESSAGE == "Enter at most two decimal places."


@pytest.mark.parametrize(
    ("value", "text"),
    [(None, None), (Decimal("3.25"), "3.25"), (Decimal(3), "3.00")],
)
def test_an_estimate_is_shown_with_two_decimals(
    value: Decimal | None, text: str | None
) -> None:
    assert format_estimated_rating(value) == text
