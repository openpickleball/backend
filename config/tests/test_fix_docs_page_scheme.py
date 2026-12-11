"""The docs page never redirects to itself over a local TLS tunnel (#578).

With DEBUG on, SECURE_PROXY_SSL_HEADER is unset, so a request that
reached the tunnel over https arrives as http. The page's host matches
BACKEND_URL's, so it must serve the page, not redirect to the same URL.
"""

from django.test import Client
from pytest_django.fixtures import Settings


def test_a_matching_host_over_http_gets_the_page(settings: Settings) -> None:
    settings.DEBUG = True
    settings.BACKEND_URL = "https://dev.example.org"
    settings.ALLOWED_HOSTS = ["dev.example.org"]

    response = Client().get("/api/v1/docs", HTTP_HOST="dev.example.org")

    assert response.status_code == 200
