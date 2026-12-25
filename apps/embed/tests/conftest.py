"""Fixtures for the rating card tests."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from pytest_django.live_server_helper import LiveServer

from apps.embed.tests.browser import Open, Site, find_chrome, run_page, serve


@pytest.fixture(autouse=True)
def _clear_throttles() -> Iterator[None]:
    """The card's throttle counts in the cache: start each test empty."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _cards_on(settings: Any) -> None:
    """``RATING_CARDS_ENABLED`` is off unless set, in tests too."""
    settings.RATING_CARDS_ENABLED = True


@pytest.fixture
def site(settings: Any, live_server: LiveServer) -> Iterator[tuple[Site, str]]:
    settings.EMBED_CARD_THROTTLE_PER_MINUTE = 100_000
    # The tests' pages are on plain http, which only a sandbox may list.
    settings.OPEN_SANDBOX = True
    with serve(live_server.url.removeprefix("http://")) as serving:
        yield serving


@pytest.fixture
def open_page(site: tuple[Site, str], tmp_path: Path) -> Open:
    """Open a page with these checks, and return what they found."""
    pages, address = site

    def opened(script: str, *, text_size: int = 16, **page: Any) -> Any:
        pages.add("/club", script, **page)
        return run_page(
            find_chrome(), pages, f"{address}/club", tmp_path, text_size=text_size
        )

    return opened
