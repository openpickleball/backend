"""CORS for the public Organizer listing (#539, ADR 0124).

Browsers on https://openpb.org and https://www.openpb.org read the
listing cross-origin. Those origins get no CORS header on any other path,
and no other origin gets one on the listing beyond what
``CORS_ALLOWED_ORIGINS`` already allows. Made-up data only.
"""

from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse

from apps.clubs.cors import LISTING_PATH

pytestmark = pytest.mark.django_db

ACAO = "Access-Control-Allow-Origin"
OPENPB = ("https://openpb.org", "https://www.openpb.org")


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


def _get(path: str, origin: str, method: str = "get", **headers: str) -> Any:
    return getattr(Client(), method)(path, headers={"Origin": origin, **headers})


def _preflight(path: str, origin: str, method: str = "GET") -> Any:
    return Client().options(
        path,
        headers={"Origin": origin, "Access-Control-Request-Method": method},
    )


def test_the_receiver_path_is_the_operations_path() -> None:
    assert reverse("api-v1:list_listed_organizers") == LISTING_PATH


def test_settings_fix_the_two_origins() -> None:
    from django.conf import settings

    assert tuple(settings.ORGANIZER_LISTING_ORIGINS) == OPENPB


@pytest.mark.parametrize("origin", OPENPB)
def test_openpb_reads_the_listing(origin: str) -> None:
    response = _get(LISTING_PATH, origin)

    assert response.status_code == 200
    assert response[ACAO] == origin
    assert "Access-Control-Allow-Credentials" not in response
    assert "origin" in response["Vary"].lower()


@pytest.mark.parametrize("origin", OPENPB)
def test_openpb_preflight_is_answered(origin: str) -> None:
    response = _preflight(LISTING_PATH, origin)

    assert response.status_code == 200
    assert response[ACAO] == origin


@pytest.mark.parametrize("method", ["HEAD", "PUT", "POST", "DELETE"])
def test_a_preflight_for_another_method_gets_no_header(method: str) -> None:
    response = _preflight(LISTING_PATH, OPENPB[0], method)

    assert ACAO not in response


@pytest.mark.parametrize("method", ["head", "post", "put", "delete"])
def test_another_method_gets_no_header(method: str) -> None:
    # The operation answers GET only; HEAD is a 405 like any other method.
    assert ACAO not in _get(LISTING_PATH, OPENPB[0], method)


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "http://openpb.org",
        "https://openpb.org.evil.example",
        "https://app.openpb.org",
        "https://openpb.org:443",
        "null",
    ],
)
def test_another_origin_gets_no_header_on_the_listing(origin: str) -> None:
    assert ACAO not in _get(LISTING_PATH, origin)
    assert ACAO not in _preflight(LISTING_PATH, origin)


@pytest.mark.parametrize("origin", OPENPB)
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/health/live",
        "/api/v1/status/ratings",
        f"{LISTING_PATH}/",
        "/api/v1/organizers/listing2",
        "/api/v1/organizer/organizers",
        "/_allauth/browser/v1/config",
        "/_allauth/app/v1/config",
    ],
)
def test_openpb_gets_no_header_on_any_other_path(origin: str, path: str) -> None:
    assert ACAO not in _get(path, origin)
    assert ACAO not in _preflight(path, origin)


@override_settings(CORS_ALLOWED_ORIGINS=["https://app.example.org"])
def test_an_allowed_origin_keeps_its_access() -> None:
    response = _get(LISTING_PATH, "https://app.example.org")

    assert response[ACAO] == "https://app.example.org"
    assert ACAO not in _get("/api/v1/health/live", OPENPB[0])
