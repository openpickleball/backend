"""The results file's ``playedAt`` column (#941, ADR 0179).

Optional and last, after ``matchNumber``: a file without it reads as
before. It takes the same text as the partner format's ``played_at``.
Made-up data only.
"""

import csv
import io
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime
from typing import Any
from unittest import mock

import pytest

from apps.matches import tasks
from apps.matches.csv_format import (
    ALL_COLUMNS,
    COLUMNS,
    NUMBERED_COLUMNS,
    CsvFileError,
    CsvIssue,
    CsvMatch,
    CsvRowError,
    match_issue_columns,
    parse_results_csv,
)
from apps.matches.models import Match
from apps.matches.services import MatchIssue
from apps.matches.start_time import (
    START_DATE_MESSAGE,
    START_TIME_MESSAGE,
    UTC_OFFSET_MESSAGE,
)
from apps.matches.tests.results_file_builders import organizer_member, row
from apps.matches.tests.results_preview_builders import parity
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

START = "2026-06-01T18:30-05:00"

REFUSED = [
    pytest.param("6:30 pm", "invalid_played_at", START_TIME_MESSAGE, id="form"),
    pytest.param(
        "2026-06-01T18:30", "utc_offset_required", UTC_OFFSET_MESSAGE, id="no-offset"
    ),
    pytest.param(
        "2026-06-01T18:30Z", "utc_offset_required", UTC_OFFSET_MESSAGE, id="z"
    ),
    pytest.param(
        "2026-06-02T18:30-05:00",
        "played_at_not_on_played_on",
        START_DATE_MESSAGE,
        id="other-date",
    ),
]


@pytest.fixture(autouse=True)
def no_queue() -> Iterator[Any]:
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create(), PlayerFactory.create()]


def _content(
    rows: Sequence[Sequence[str]], header: Sequence[str] = ALL_COLUMNS
) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode()


def _row(
    players: Sequence[Player], start: str, *, loser: int = 7, number: str = ""
) -> list[str]:
    return [*row(players[0], players[1], loser), number, start]


def _match(content: bytes) -> CsvMatch:
    (parsed,) = parse_results_csv(content).rows
    assert isinstance(parsed, CsvMatch)
    return parsed


def _issues(content: bytes) -> tuple[CsvIssue, ...]:
    (parsed,) = parse_results_csv(content).rows
    assert isinstance(parsed, CsvRowError)
    return parsed.issues


# The header


def test_the_column_is_the_last_of_the_layout() -> None:
    assert (*COLUMNS, "matchNumber") == NUMBERED_COLUMNS
    assert (*NUMBERED_COLUMNS, "playedAt") == ALL_COLUMNS
    assert [len(c) for c in (COLUMNS, NUMBERED_COLUMNS, ALL_COLUMNS)] == [22, 23, 24]


def test_the_shorter_files_have_no_start_time(players: list[Player]) -> None:
    cells = _row(players, "")

    assert _match(_content([cells[:22]], COLUMNS)).played_at is None
    assert _match(_content([cells[:23]], NUMBERED_COLUMNS)).played_at is None


def test_the_header_ignores_case_and_empty_cells_after_it(
    players: list[Player],
) -> None:
    header = [*NUMBERED_COLUMNS, " PLAYEDAT ", "", ""]

    assert _match(_content([_row(players, START)], header)).played_at is not None


@pytest.mark.parametrize(
    ("header", "message"),
    [
        ([*COLUMNS, "playedAt"], "Column 23 must be the matchNumber column."),
        (
            [*COLUMNS, "playedAt", "matchNumber"],
            "Column 23 must be the matchNumber column.",
        ),
        ([*NUMBERED_COLUMNS, "notes"], "Column 24 must be the playedAt column."),
        (
            [*ALL_COLUMNS, "notes"],
            "The first row that is not blank must be the header, with 22 "
            "columns, 23 with matchNumber, or 24 with matchNumber and playedAt.",
        ),
    ],
)
def test_another_header_says_which_columns_belong_there(
    players: list[Player], header: list[str], message: str
) -> None:
    with pytest.raises(CsvFileError) as caught:
        parse_results_csv(_content([_row(players, START)], header))

    assert (caught.value.code, caught.value.message) == ("bad_header", message)


# The cell


@pytest.mark.parametrize("cell", [START, f"  {START} "])
def test_a_start_time_is_read_with_its_offset(cell: str, players: list[Player]) -> None:
    played_at = _match(_content([_row(players, cell)])).played_at

    assert played_at is not None
    assert played_at.isoformat() == "2026-06-01T18:30:00-05:00"


@pytest.mark.parametrize("cell", ["", "  "])
def test_an_empty_cell_means_no_start_time(cell: str, players: list[Player]) -> None:
    assert _match(_content([_row(players, cell)])).played_at is None


def test_a_row_may_end_before_the_column(players: list[Player]) -> None:
    assert _match(_content([_row(players, "")[:22]])).played_at is None


@pytest.mark.parametrize(("cell", "code", "message"), REFUSED)
def test_a_refused_start_time_names_its_column(
    cell: str, code: str, message: str, players: list[Player]
) -> None:
    assert _issues(_content([_row(players, cell)])) == (
        CsvIssue(("playedAt",), code, message),
    )


def test_a_bad_date_is_not_compared_with_the_start_time(players: list[Player]) -> None:
    cells = _row(players, START)
    cells[3] = "06/01/2026"

    assert [issue.code for issue in _issues(_content([cells]))] == ["invalid_date"]


def test_the_issues_come_in_the_order_of_the_columns(players: list[Player]) -> None:
    cells = _row(players, "noon", number="A")
    cells[1] = "TIMED"

    assert [issue.columns for issue in _issues(_content([cells]))] == [
        ("scoreType",),
        ("matchNumber",),
        ("playedAt",),
    ]


def test_a_cell_under_no_header_is_an_extra_cell(players: list[Player]) -> None:
    (issue,) = _issues(_content([_row(players, START)], NUMBERED_COLUMNS))

    assert issue.code == "extra_columns"


@pytest.mark.parametrize("field", ["played_at", "played_at_utc_offset"])
def test_a_refusal_by_the_match_rules_names_the_column(
    field: str, players: list[Player]
) -> None:
    parsed = _match(_content([_row(players, START)]))

    assert match_issue_columns(MatchIssue(field, "invalid", "Made up."), parsed) == (
        "playedAt",
    )


# The upload and its preview


def test_an_upload_stores_each_rows_start_time_and_a_preview_nothing(
    players: list[Player],
) -> None:
    event, member = organizer_member()
    rows = [
        _row(players, START, loser=7),
        _row(players, "", loser=5),
        _row(players, "2026-06-01T08:00+10:00", loser=3),
    ]

    _error, stored = parity(member, event, _content(rows))

    assert [result["result"] for result in stored] == ["recorded"] * 3
    assert list(
        Match.objects.order_by("sequence").values_list(
            "played_on", "played_at", "played_at_utc_offset"
        )
    ) == [
        (date(2026, 6, 1), datetime(2026, 6, 1, 23, 30, tzinfo=UTC), -300),
        (date(2026, 6, 1), None, None),
        (date(2026, 6, 1), datetime(2026, 5, 31, 22, tzinfo=UTC), 600),
    ]
    assert "18:30" not in str(stored)


@pytest.mark.parametrize(("cell", "code", "message"), REFUSED)
def test_the_preview_and_the_upload_refuse_the_same_row(
    cell: str, code: str, message: str, players: list[Player]
) -> None:
    event, member = organizer_member()
    rows = [_row(players, cell, loser=7), _row(players, START, loser=5)]

    _error, stored = parity(member, event, _content(rows))

    assert [result["result"] for result in stored] == ["failed", "recorded"]
    assert stored[0]["issues"] == [
        {"columns": ["playedAt"], "code": code, "message": message}
    ]


def test_a_duplicate_row_adds_no_time_to_the_stored_match(
    players: list[Player],
) -> None:
    event, member = organizer_member()
    parity(member, event, _content([_row(players, "")]))

    _error, stored = parity(member, event, _content([_row(players, START)]))

    assert [result["result"] for result in stored] == ["duplicate"]
    assert Match.objects.get().played_at is None
