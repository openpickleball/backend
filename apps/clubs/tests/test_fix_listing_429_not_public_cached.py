"""A throttled answer from the public listing is never publicly cached.

Only the 200 of ``list_listed_organizers`` carries
``Cache-Control: public, max-age=300`` (#539, ADR 0124). A 429 must not:
a shared cache would serve the refusal to every client for five minutes.
Made-up data only.
"""

import pytest
from django.core.cache import cache
from django.test import Client, override_settings

from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

LISTING = "/api/v1/organizers/listing"
NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    cache.clear()
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: NOW))


@override_settings(
    API_CLIENT_IP_THROTTLE_PER_MINUTE=1, API_CLIENT_IP_THROTTLE_PER_DAY=100
)
def test_a_throttled_answer_is_not_publicly_cached() -> None:
    headers = {"do-connecting-ip": "203.0.113.39"}
    first = Client().get(LISTING, headers=headers)
    throttled = Client().get(LISTING, headers=headers)

    assert first.status_code == 200
    assert first["Cache-Control"] == "public, max-age=300"
    assert throttled.status_code == 429
    assert throttled["Retry-After"]
    cache_control = throttled.headers.get("Cache-Control", "")
    assert "public" not in cache_control
    assert "max-age=300" not in cache_control
