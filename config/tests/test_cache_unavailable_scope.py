"""The 503 for a cache that does not answer covers three areas only (#933).

The rating card and the admin keep Django's 500. Made-up data only.
"""

from typing import Any

import pytest
import redis
from django.http import HttpResponse
from django.test import Client, RequestFactory

from config.tests.broken_cache import broken_cache
from config.unavailable import CacheUnavailableMiddleware

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "path",
    ["/admin/", "/embed/x", "/", "/api/v2/me", "/oauthx/", "/x/oauth/token/"],
)
def test_a_path_elsewhere_is_left_alone(path: str) -> None:
    middleware = CacheUnavailableMiddleware(lambda request: HttpResponse())
    error = redis.exceptions.ConnectionError("made up")

    assert middleware.process_exception(RequestFactory().get(path), error) is None


def test_the_rating_card_keeps_its_500(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = Client(raise_request_exception=False)

    with broken_cache("refuses", settings, monkeypatch):
        response = client.get("/embed/v1/players/zzz/card")

    assert response.status_code == 500


@pytest.mark.parametrize("path", ["/api/v1/health/live", "/api/v1/health/ready"])
def test_the_health_checks_keep_their_own_answers(
    path: str, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with broken_cache("refuses", settings, monkeypatch):
        response = Client().get(path)

    expected = {"/api/v1/health/live": (200, "ok")}.get(path, (503, "unavailable"))
    assert (response.status_code, response.json()["status"]) == expected
    assert "Retry-After" not in response
