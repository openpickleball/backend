"""A results file over the row limit (#760).

A file of one mebibyte can hold half a million rows, and the preview reads
it while a request waits. So no row past the limit is checked or kept,
while the answer stays the one the whole file gives. Made-up data only.
"""

from collections.abc import Callable
from typing import Any
from unittest import mock

import pytest

from apps.accounts.models import User
from apps.events.models import Event
from apps.matches import csv_format, results_files, tasks
from apps.matches.models import ResultsFile
from apps.matches.results_files import (
    create_results_file,
    preview_results_file,
    process_results_file,
)
from apps.matches.tests.repeat_builders import an_event, member_of
from apps.matches.tests.results_preview_builders import csv_file

pytestmark = pytest.mark.django_db

HEADER = csv_file([])
LIMIT = 2


def _previewed(member: User, event: Event, content: bytes) -> tuple[str, int]:
    preview = preview_results_file(
        account=member, event=event, content=content, game_target=11, location=""
    )
    return preview.error_code, len(preview.report)


def _uploaded(member: User, event: Event, content: bytes) -> tuple[str, int]:
    with mock.patch.object(tasks.process_results_file, "delay"):
        sent = create_results_file(
            account=member, event=event, content=content, game_target=11, location=""
        )
    process_results_file(sent.pk)
    stored = ResultsFile.objects.get(pk=sent.pk)
    return stored.error_code, len(stored.report)


@pytest.fixture(params=[_previewed, _uploaded], ids=["preview", "upload"])
def answer(request: pytest.FixtureRequest) -> Callable[[bytes], tuple[str, int]]:
    event = an_event()
    member = member_of(event)
    read: Callable[..., tuple[str, int]] = request.param
    return lambda content: read(member, event, content)


@pytest.mark.parametrize("rows", [3, 50])
def test_no_row_past_the_limit_is_checked(
    answer: Callable[[bytes], tuple[str, int]], rows: int
) -> None:
    parse_row = csv_format._parse_row
    checked: list[int] = []

    def counted(record: list[str], row_number: int, *args: Any, **kwargs: Any) -> Any:
        checked.append(row_number)
        return parse_row(record, row_number, *args, **kwargs)

    with (
        mock.patch.object(results_files, "MAX_ROWS", LIMIT),
        mock.patch.object(csv_format, "_parse_row", counted),
    ):
        found = answer(HEADER + b"x\n" * rows)

    assert found == ("too_many_rows", 0)
    assert len(checked) <= LIMIT


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        # What is wrong with the file comes first, wherever it is.
        (HEADER + b"x\n" * 9 + b"\xff\n", ("not_utf8", 0)),
        (HEADER + b"x\n" * 9 + b"\x00\n", ("malformed", 0)),
        (HEADER + b"x\n" * 9 + b'"never closed', ("malformed", 0)),
        (HEADER + b"x\n" * 9 + b'"a"b\n', ("malformed", 0)),
        (b"a,b,c\n" + b"x\n" * 9 + b'"never closed', ("malformed", 0)),
        (b"a,b,c\n" + b"x\n" * 9, ("bad_header", 0)),
        (b"\n\n", ("no_rows", 0)),
        (HEADER + b"\n \n,,\n" * 9, ("no_rows", 0)),
        (HEADER + b"x\n" * 3, ("too_many_rows", 0)),
        # A blank row is no match row.
        (HEADER + b"\n" + b"x\n" * 2 + b"\n,,\n" * 9, ("", 2)),
    ],
)
def test_what_is_wrong_with_the_whole_file_keeps_its_order(
    answer: Callable[[bytes], tuple[str, int]],
    content: bytes,
    expected: tuple[str, int],
) -> None:
    with mock.patch.object(results_files, "MAX_ROWS", LIMIT):
        assert answer(content) == expected
