"""``docs/security/endpoint-access.md`` has one row for each live route (#978).

A new operation, allauth route, or admin page fails here until the document
says who may call it and names a test. The first tests check the comparison
itself, with made-up rows.
"""

from collections import Counter

import pytest

from config.tests.endpoint_access import (
    ANY,
    DOCUMENT,
    Row,
    expand,
    is_a_test,
    live_routes,
    not_live,
    not_served_paths,
    read_rows,
    unlisted,
)

HEADER = (
    "| Operation | Who may call it | Record | What ties it to the caller | Tests |\n"
    "| --- | --- | --- | --- | --- |\n"
)
THIS_TEST = "config/tests/test_endpoint_access.py::test_every_live_route_has_a_row"


@pytest.fixture(scope="module")
def rows() -> list[Row]:
    return read_rows(DOCUMENT.read_text())


def _names(rows: list[Row]) -> list[str]:
    return [row.name for row in rows]


# The comparison.


def test_a_row_is_read_from_its_table() -> None:
    text = f"Some text.\n\n{HEADER}| `get_it` | Anyone. | It. | None. | `a::b`<br>`c::d` |\n"

    assert read_rows(text) == [
        Row("get_it", "Anyone.", "It.", "None.", ("a::b", "c::d"))
    ]


def test_a_row_with_a_missing_cell_is_an_error() -> None:
    with pytest.raises(ValueError, match="Not 5 cells"):
        read_rows(f"{HEADER}| `get_it` | Anyone. | It. | `a::b` |\n")


def test_a_route_without_a_row_is_found() -> None:
    live = {"get_it", "GET /_allauth/browser/v1/x", "GET /_allauth/app/v1/x"}

    assert unlisted(["GET /_allauth/{client}/v1/x"], live) == ["get_it"]
    assert unlisted(["get_it", "GET /_allauth/app/v1/x"], live) == [
        "GET /_allauth/browser/v1/x"
    ]


def test_a_method_without_a_row_is_found() -> None:
    live = {"GET /x", "POST /x"}

    assert unlisted(["GET /x"], live) == ["POST /x"]


def test_a_row_without_a_route_is_found() -> None:
    live = {"get_it", "GET /_allauth/browser/v1/x", f"{ANY} /card"}
    names = ["get_it", "gone", "DELETE /x", "GET /_allauth/{client}/v1/x", "GET /card"]

    assert not_live(names, live) == [
        "DELETE /x",
        "GET /_allauth/{client}/v1/x",
        "gone",
    ]


def test_a_test_that_does_not_exist_is_found() -> None:
    assert is_a_test(THIS_TEST)
    assert not is_a_test(f"{THIS_TEST}_renamed")
    assert not is_a_test("config/tests/test_gone.py::test_every_live_route_has_a_row")
    # A helper is not a test.
    assert not is_a_test("config/tests/test_endpoint_access.py::_names")


# The document.


def test_every_live_route_has_a_row(rows: list[Row]) -> None:
    assert unlisted(_names(rows), live_routes()) == []


def test_every_row_names_a_live_route_once(rows: list[Row]) -> None:
    names = _names(rows)

    assert not_live(names, live_routes()) == []
    assert [name for name, count in Counter(names).items() if count > 1] == []


def test_every_cell_is_filled_in(rows: list[Row]) -> None:
    assert [row.name for row in rows if not (row.who and row.record and row.tie)] == []


def test_every_row_names_a_test_that_exists(rows: list[Row]) -> None:
    assert [row.name for row in rows if not row.tests] == []
    missing = {test for row in rows for test in row.tests if not is_a_test(test)}
    assert missing == set()


def test_a_route_that_is_not_served_says_so(rows: list[Row]) -> None:
    said = {
        route.partition(" ")[2]
        for row in rows
        if row.name.startswith(f"{ANY} ") and row.who == "Nobody."
        for route in expand(row.name)
    }

    assert said == not_served_paths()
