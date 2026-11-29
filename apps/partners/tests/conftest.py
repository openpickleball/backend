"""Fixtures for the partners tests."""

from collections.abc import Iterator

import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def _clear_throttles() -> Iterator[None]:
    """The token endpoint's throttle counts in the cache: start each test empty."""
    cache.clear()
    yield
    cache.clear()
