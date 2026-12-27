"""A status link must not lead to another host (#805).

Browsers read a backslash as a slash, and drop a tab or a new line inside
an address, so each of these paths would open evil.example.
"""

import pytest

from apps.charts.components import Status, StatusTile


@pytest.mark.parametrize(
    "href",
    [
        "/\\evil.example",
        "/\t/evil.example",
        "/\n/evil.example",
        "/\r/evil.example",
        "https://a.example\\@evil.example",
        "/a b",
        "/a\x00b",
        "/a\n",
    ],
)
def test_a_link_with_a_backslash_space_or_control_is_refused(href: str) -> None:
    with pytest.raises(ValueError, match="href"):
        StatusTile("worker", "Worker", Status.OK, "Fine", href=href)


@pytest.mark.parametrize(
    "href", ["/", "/admin/operations/?tab=tasks", "#web", "https://openpb.org/a"]
)
def test_an_ordinary_link_is_kept(href: str) -> None:
    assert StatusTile("worker", "Worker", Status.OK, "Fine", href=href).href == href
