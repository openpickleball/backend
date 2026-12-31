"""The one parser of a match's start time (#941). Made-up data only.

The partner format's ``played_at`` and the CSV column ``playedAt`` both go
through it, so they take the same text and refuse it with the same codes.
"""

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from apps.matches.start_time import (
    StartTimeError,
    check_start_date,
    offset_minutes,
    parse_start_time,
)


@pytest.mark.parametrize(
    ("text", "local", "minutes"),
    [
        ("2026-06-01T18:30-05:00", datetime(2026, 6, 1, 18, 30), -300),
        ("2026-06-01T18:30:15-05:00", datetime(2026, 6, 1, 18, 30, 15), -300),
        (
            "2026-06-01T18:30:15.5+05:30",
            datetime(2026, 6, 1, 18, 30, 15, 500_000),
            330,
        ),
        # Digits past six are dropped, not rounded.
        (
            "2026-06-01T18:30:15.123456999+00:00",
            datetime(2026, 6, 1, 18, 30, 15, 123_456),
            0,
        ),
        ("2026-06-01T00:00+14:00", datetime(2026, 6, 1), 840),
        ("2026-06-01T23:59-12:00", datetime(2026, 6, 1, 23, 59), -720),
        ("2026-06-01T06:00-00:30", datetime(2026, 6, 1, 6), -30),
        # Never converted to UTC, where these have no date.
        ("0001-01-01T00:00+05:00", datetime(1, 1, 1), 300),
        ("9999-12-31T23:59-05:00", datetime(9999, 12, 31, 23, 59), -300),
    ],
)
def test_a_time_with_its_offset_is_read(
    text: str, local: datetime, minutes: int
) -> None:
    parsed = parse_start_time(text)

    assert parsed.replace(tzinfo=None) == local
    assert parsed.tzinfo == timezone(timedelta(minutes=minutes))
    assert offset_minutes(parsed) == minutes


def test_the_instant_is_the_one_the_text_names() -> None:
    parsed = parse_start_time("2026-06-01T18:30-05:00")

    assert parsed == datetime(2026, 6, 1, 23, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        1_780_000_000,
        1_780_000_000.5,
        b"2026-06-01T18:30-05:00",
        datetime(2026, 6, 1, 18, 30, tzinfo=UTC),
        [],
        {},
        "",
        " ",
        "2026-06-01",
        "18:30-05:00",
        "1780000000",
        "2026-06-01 18:30-05:00",
        "2026-06-01t18:30-05:00",
        " 2026-06-01T18:30-05:00",
        "2026-06-01T18:30-05:00\n",
        "2026-06-01T18-05:00",
        "20260601T1830-05:00",
        "2026-W23-1T18:30-05:00",
        "2026-06-01T18:30-0500",
        "2026-06-01T18:30-05",
        "2026-06-01T18:30-05:00:00",
        "2026-06-01T18:30 -05:00",
        "2026-06-01T18:30\u221205:00",
        "2026-06-01T18:30-05:00[America/Chicago]",
        "2026-06-01T18:30:15,5-05:00",
        "2026-06-01T18:30:15.-05:00",
        "2026-06-01T18:30:15.1234567890-05:00",
        "2026-06-01T18:30.5-05:00",
        "\u0662\u0660\u0662\u0666-06-01T18:30-05:00",
        "2026-02-30T18:30-05:00",
        "2026-13-01T18:30-05:00",
        "0000-01-01T18:30-05:00",
        "2026-06-01T24:00-05:00",
        "2026-06-01T25:00-05:00",
        "2026-06-01T18:60-05:00",
        "2026-06-01T18:30:60-05:00",
        "2026-06-01T18:30+14:01",
        "2026-06-01T18:30-12:01",
        "2026-06-01T18:30+99:00",
        "2026-06-01T18:30+05:60",
        # A bad date is the first problem, even with no offset.
        "2026-02-30T18:30",
        "2026-06-01T24:00Z",
        "9" * 100_000,
    ],
)
def test_any_other_value_is_refused(value: object) -> None:
    with pytest.raises(StartTimeError) as caught:
        parse_start_time(value)

    assert caught.value.code == "invalid_played_at"
    assert caught.value.message == (
        "Enter the start time as YYYY-MM-DDTHH:MM and the UTC offset, such as "
        "2026-06-01T18:30-05:00."
    )


@pytest.mark.parametrize(
    "text",
    [
        "2026-06-01T18:30",
        "2026-06-01T18:30:15",
        "2026-06-01T18:30:15.123",
        "2026-06-01T18:30Z",
        "2026-06-01T18:30:15z",
        "2026-06-01T18:30-00:00",
    ],
)
def test_a_time_that_does_not_give_the_places_offset_asks_for_it(text: str) -> None:
    with pytest.raises(StartTimeError) as caught:
        parse_start_time(text)

    assert caught.value.code == "utc_offset_required"
    assert caught.value.message == (
        "Give the UTC offset where the match was played, such as -05:00, not Z."
    )


def test_the_date_written_in_the_time_must_be_the_date_played() -> None:
    # 23:30 UTC on June 1 and 04:30 UTC on June 2: only the local date counts.
    for text in ("2026-06-01T18:30-05:00", "2026-06-01T23:30-05:00"):
        check_start_date(parse_start_time(text), date(2026, 6, 1))

    with pytest.raises(StartTimeError) as caught:
        check_start_date(parse_start_time("2026-06-01T23:30-05:00"), date(2026, 6, 2))

    assert caught.value.code == "played_at_not_on_played_on"
    assert caught.value.message == (
        "The start time must be on the date played, in local time."
    )
