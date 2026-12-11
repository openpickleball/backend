"""The docs page normalizes both hosts' default ports alike (#578).

`BACKEND_URL=https://dev.example.org:80` is a valid origin. Behind a
local TLS tunnel with DEBUG on, the request reads as http with Host
`dev.example.org:80`: the same host, so the page is served, not
redirected to its own URL.
"""

from django.test import Client
from pytest_django.fixtures import Settings


def test_a_default_port_on_either_side_is_the_same_host(settings: Settings) -> None:
    settings.DEBUG = True
    settings.BACKEND_URL = "https://dev.example.org:80"
    settings.ALLOWED_HOSTS = ["dev.example.org"]

    response = Client().get("/api/v1/docs", HTTP_HOST="dev.example.org:80")

    assert response.status_code == 200
