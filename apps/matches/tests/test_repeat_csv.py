"""The results file's ``matchNumber`` column (#712, ADR 0148).

Optional, after the 22: a file without it still works. It tells two matches of
the same teams on one day apart when their scores are equal. Made-up data
only.
"""

import csv
import io
from collections.abc import Iterator, Sequence
from typing import Any
from unittest import mock

import pytest

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches import tasks
from apps.matches.csv_format import (
    COLUMNS,
    NUMBERED_COLUMNS,
    CsvFileError,
    CsvMatch,
    CsvRowError,
    parse_results_csv,
)
from apps.matches.models import GameTarget, Match, ResultsFile
from apps.matches.results_files import create_results_file, process_results_file
from apps.matches.tests.repeat_builders import counted, live, member_of, open_holds
from apps.matches.tests.results_file_builders import (
    another_senders_match,
    organizer_member,
    row,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_queue() -> Iterator[Any]:
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create(), PlayerFactory.create()]


def _content(
    rows: Sequence[Sequence[str]], header: Sequence[str] = NUMBERED_COLUMNS
) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode()


def _row(players: Sequence[Player], loser: int, number: str = "") -> list[str]:
    return [*row(players[0], players[1], loser), number]


# Parsing


def test_the_column_follows_the_22_of_the_layout() -> None:
    assert (*COLUMNS, "matchNumber") == NUMBERED_COLUMNS


@pytest.mark.parametrize(
    ("cell", "number"),
    [
        ("1", 1),
        (" 12 ", 12),
        ("007", 7),
        ("999999", 999_999),
        ("0000999999", 999_999),
        ("", None),
        ("  ", None),
    ],
)
def test_a_number_is_read(cell: str, number: int | None, players: list[Player]) -> None:
    (parsed,) = parse_results_csv(_content([_row(players, 7, cell)])).rows

    assert isinstance(parsed, CsvMatch)
    assert parsed.match_number == number


@pytest.mark.parametrize(
    "cell",
    ["0", "000", "1000000", "1.0", "-1", "+1", "1e3", "A", "1 2", "٣", "²", "9" * 5000],
)
def test_any_other_number_fails_the_row(cell: str, players: list[Player]) -> None:
    (parsed,) = parse_results_csv(_content([_row(players, 7, cell)])).rows

    assert isinstance(parsed, CsvRowError)
    (issue,) = parsed.issues
    assert (issue.columns, issue.code) == (("matchNumber",), "invalid_match_number")
    assert cell not in issue.message


def test_a_file_without_the_column_still_works(players: list[Player]) -> None:
    content = _content([row(players[0], players[1], 7)], COLUMNS)

    (parsed,) = parse_results_csv(content).rows

    assert isinstance(parsed, CsvMatch)
    assert parsed.match_number is None


def test_a_number_under_no_header_is_an_extra_cell(players: list[Player]) -> None:
    (parsed,) = parse_results_csv(_content([_row(players, 7, "1")], COLUMNS)).rows

    assert isinstance(parsed, CsvRowError)
    assert [issue.code for issue in parsed.issues] == ["extra_columns"]


def test_the_header_ignores_case_and_refuses_another_name(
    players: list[Player],
) -> None:
    rows = [_row(players, 7, "3")]
    (parsed,) = parse_results_csv(_content(rows, [*COLUMNS, " MATCHNUMBER "])).rows
    assert isinstance(parsed, CsvMatch)

    with pytest.raises(CsvFileError) as caught:
        parse_results_csv(_content(rows, [*COLUMNS, "notes"]))

    assert caught.value.code == "bad_header"
    assert "matchNumber" in caught.value.message
    assert "notes" not in caught.value.message


def test_a_cell_past_the_number_is_an_extra_cell(players: list[Player]) -> None:
    (parsed,) = parse_results_csv(_content([[*_row(players, 7, "1"), "note"]])).rows

    assert isinstance(parsed, CsvRowError)
    assert [issue.code for issue in parsed.issues] == ["extra_columns"]


# Uploads


def _report(
    member: User, event: Event, rows: Sequence[Sequence[str]]
) -> list[dict[str, Any]]:
    results_file = create_results_file(
        account=member,
        event=event,
        content=_content(rows),
        game_target=GameTarget.ELEVEN,
        location="",
    )
    process_results_file(results_file.pk)
    report: list[dict[str, Any]] = ResultsFile.objects.get(pk=results_file.pk).report
    return report


def _issue(result: dict[str, Any]) -> tuple[str, str]:
    (issue,) = result["issues"]
    return issue["code"], issue["message"]


def _results(report: list[dict[str, Any]]) -> list[str]:
    return [result["result"] for result in report]


def test_equal_scores_with_numbers_are_two_matches(players: list[Player]) -> None:
    event, member = organizer_member()
    rows = [_row(players, 7, "1"), _row(players, 7, "2")]

    assert _results(_report(member, event, rows)) == ["recorded", "recorded"]
    assert _results(_report(member, event, rows)) == ["duplicate", "duplicate"]
    assert _results(_report(member_of(event), event, rows[::-1])) == [
        "duplicate",
        "duplicate",
    ]

    assert (counted(), live(), open_holds()) == (2, 2, 0)
    assert set(Match.objects.values_list("match_number", flat=True)) == {1, 2}


def test_equal_scores_without_numbers_say_how_to_add_one(
    players: list[Player],
) -> None:
    event, member = organizer_member()

    report = _report(member, event, [_row(players, 7), _row(players, 7)])

    assert _results(report) == ["recorded", "duplicate"]
    code, message = _issue(report[1])
    assert code == "duplicate_match"
    assert "matchNumber" in message
    # Then with numbers: only what is missing is added.
    numbered = [_row(players, 7, "1"), _row(players, 7, "2")]
    assert _results(_report(member, event, numbered)) == ["duplicate", "recorded"]
    assert (counted(), live()) == (2, 2)


def test_a_used_number_is_named(players: list[Player]) -> None:
    event, member = organizer_member()
    _report(member, event, [_row(players, 7, "1")])

    (result,) = _report(member, event, [_row(players, 5, "1")])

    assert result["result"] == "duplicate"
    assert _issue(result)[0] == "match_number_used"
    assert result["match"] == Match.objects.get().public_code


def test_another_members_used_number_names_no_match(players: list[Player]) -> None:
    event, member = organizer_member()
    _report(member, event, [_row(players, 7, "1")])
    code = str(Match.objects.get().public_code)

    (result,) = _report(member_of(event), event, [_row(players, 5, "1")])

    assert result["match"] is None
    assert code not in str(result)


def test_a_lone_second_number_says_to_list_both(players: list[Player]) -> None:
    event, member = organizer_member()
    another_senders_match(players[0], players[1], 7)

    (result,) = _report(member, event, [_row(players, 7, "2")])

    code, message = _issue(result)
    assert (result["result"], code) == ("duplicate", "duplicate_match")
    assert "lists every" in message
    assert live() == 1
