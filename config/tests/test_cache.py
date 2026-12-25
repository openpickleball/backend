"""The test run uses an in-memory cache, not the Valkey server.

Settings point the default cache at REDIS_URL. The test runner swaps it
for LocMemCache so the suite needs no cache server.
"""

from django.core.cache import caches
from django.core.cache.backends.locmem import LocMemCache


def test_default_cache_is_in_memory() -> None:
    assert isinstance(caches["default"], LocMemCache)


def test_round_trip() -> None:
    cache = caches["default"]
    cache.set("test-run-key", "ok")
    assert cache.get("test-run-key") == "ok"
