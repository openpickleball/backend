"""A player search never points at a page it refuses (issue #384 review).

``has_more`` was true on a page whose next page passed the depth, and that
next page was refused, for any limit that does not divide the depth. The
last page is now cut short at the depth instead. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

SEARCH = "/api/v1/players/search"
REGION = "Quillshire"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # Throttle counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def test_following_has_more_reaches_the_depth_and_is_never_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("apps.players.api.SEARCH_DEPTH", 7)
    for number in range(9):
        PlayerFactory.create(display_name=f"Sam Made{number}", region=REGION)
    client = Client()
    client.force_login(UserFactory.create())

    pages: list[list[str]] = []
    has_more = True
    while has_more:
        params: dict[str, Any] = {
            "region": REGION,
            "limit": 3,
            "offset": 3 * len(pages),
        }
        response = client.get(SEARCH, params)
        assert response.status_code == 200, response.content
        body = response.json()
        pages.append([item["display_name"] for item in body["items"]])
        has_more = body["has_more"]

    assert pages == [
        ["Sam Made0", "Sam Made1", "Sam Made2"],
        ["Sam Made3", "Sam Made4", "Sam Made5"],
        ["Sam Made6"],
    ]
