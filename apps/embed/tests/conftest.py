"""Fixtures for the rating card tests."""

from collections.abc import Iterator

import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def _clear_throttles() -> Iterator[None]:
    """The card's throttle counts in the cache: start each test empty."""
    cache.clear()
    yield
    cache.clear()
