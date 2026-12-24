"""Comparing a results file's names stays quick for a name of any length
(#401).

NFKC takes far longer for some long text than for ordinary text of the
same length. A display name holds at most 64 characters, so a cell far
over that never matches one and is not normalized. Every other name
compares as before. The time is CPU time with a wide margin.
"""

import time

import pytest

from apps.matches.csv_format import COLUMNS, CsvMatch, parse_results_csv
from apps.matches.results_files import _name_warnings
from apps.public_ids.codes import CodeType, check_character, format_code

MAX_SECONDS = 1.0


def _code(random_part: str) -> str:
    check = check_character(f"P{random_part}")
    return format_code(CodeType.PLAYER, f"{random_part}{check}")


CODE_A = _code("7K3MQX9")
CODE_B = _code("4T8WRN2")


def _row(name: str) -> CsvMatch:
    """A singles row in which ``name`` is player A1's name."""
    cells = {
        "matchType": "S",
        "scoreType": "SIDEOUT",
        "date": "2026-11-02",
        "playerA1": f'"{name}"',
        "playerA1Id": CODE_A,
        "playerB1Id": CODE_B,
        "teamAGame1": "11",
        "teamBGame1": "4",
    }
    lines = [",".join(COLUMNS), ",".join(cells.get(label, "") for label in COLUMNS)]
    (match,) = parse_results_csv("\n".join(lines).encode()).matches
    return match


def _warned_columns(name: str, display_name: str) -> list[list[str]]:
    warnings = _name_warnings(_row(name), {CODE_A: display_name})
    return [list(warning.columns) for warning in warnings]


def test_a_long_name_is_compared_quickly() -> None:
    row = _row("\u0315\u0300" * 30_000)
    started = time.process_time()

    warnings = _name_warnings(row, {CODE_A: "Robin Quillfeather"})

    assert time.process_time() - started < MAX_SECONDS
    assert [warning.code for warning in warnings] == ["name_mismatch"]


@pytest.mark.parametrize(
    ("name", "display_name"),
    [
        ("Robin Quillfeather", "Robin Quillfeather"),
        ("  ROBIN \t quillfeather ", "Robin Quillfeather"),
        ("Robin" + " " * 5_000 + "Quillfeather", "Robin Quillfeather"),
        # Fullwidth letters, and a no-break space between the names.
        ("\uff32\uff4f\uff42\uff49\uff4e\u00a0Quillfeather", "Robin Quillfeather"),
        # A letter and a separate accent are one letter.
        ("Zoe\u0308 Quillfeather", "Zo\u00eb Quillfeather"),
    ],
)
def test_the_same_name_written_differently_gets_no_warning(
    name: str, display_name: str
) -> None:
    assert _warned_columns(name, display_name) == []


def test_another_name_gets_a_warning() -> None:
    assert _warned_columns("Sam Quillfeather", "Robin Quillfeather") == [["playerA1"]]
