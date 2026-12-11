"""The docs page compares normalized hosts before redirecting (#578).

A Host header with the scheme's default port, a trailing dot, or other
letter case names the same host as BACKEND_URL. Comparing the raw
header would redirect to the same host forever.
"""

import pytest
from django.test import Client
from pytest_django.fixtures import Settings


@pytest.mark.parametrize(
    ("host", "secure"),
    [
        ("api.example.org:443", True),
        ("API.Example.org", True),
        ("api.example.org.", True),
        ("api.example.org:80", False),
    ],
)
def test_the_same_host_gets_the_page(
    settings: Settings, host: str, secure: bool
) -> None:
    settings.BACKEND_URL = "https://api.example.org"
    settings.ALLOWED_HOSTS = ["api.example.org", "api.example.org."]

    response = Client().get("/api/v1/docs", HTTP_HOST=host, secure=secure)

    assert response.status_code == 200


def test_another_port_is_another_host(settings: Settings) -> None:
    settings.BACKEND_URL = "https://api.example.org"
    settings.ALLOWED_HOSTS = ["api.example.org"]

    response = Client().get(
        "/api/v1/docs", HTTP_HOST="api.example.org:8443", secure=True
    )

    assert response.status_code == 302
    assert response["Location"] == "https://api.example.org/api/v1/docs"
