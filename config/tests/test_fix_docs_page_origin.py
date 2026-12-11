"""The API reference page runs on the origin its document names (#578).

The served document's `servers` is BACKEND_URL. Production also routes
/api/ on the app host to Django, so a page opened there would send Try
it out requests to the API host, which `connect-src 'self'` blocks. The
page redirects to the same path on BACKEND_URL instead.
"""

from django.test import Client
from pytest_django.fixtures import Settings

PAGE = "/api/v1/docs"


def _settings(settings: Settings) -> None:
    settings.BACKEND_URL = "https://api.example.org"
    settings.ALLOWED_HOSTS = ["api.example.org", "app.example.org"]


def test_another_host_is_sent_to_backend_url(settings: Settings) -> None:
    _settings(settings)

    response = Client().get(PAGE, HTTP_HOST="app.example.org", secure=True)

    assert response.status_code == 302
    assert response["Location"] == "https://api.example.org/api/v1/docs"


def test_the_query_string_is_kept(settings: Settings) -> None:
    _settings(settings)

    response = Client().get(
        f"{PAGE}?filter=partner", HTTP_HOST="app.example.org", secure=True
    )

    assert response["Location"] == "https://api.example.org/api/v1/docs?filter=partner"


def test_only_another_scheme_gets_the_page(settings: Settings) -> None:
    # Hosts only: behind a TLS tunnel with DEBUG on the scheme reads http
    # (config/tests/test_fix_docs_page_scheme.py).
    _settings(settings)

    response = Client().get(PAGE, HTTP_HOST="api.example.org")

    assert response.status_code == 200


def test_the_backend_url_origin_gets_the_page(settings: Settings) -> None:
    _settings(settings)

    response = Client().get(PAGE, HTTP_HOST="api.example.org", secure=True)

    assert response.status_code == 200


def test_no_backend_url_serves_any_origin(settings: Settings) -> None:
    settings.BACKEND_URL = ""
    settings.ALLOWED_HOSTS = ["app.example.org"]

    response = Client().get(PAGE, HTTP_HOST="app.example.org", secure=True)

    assert response.status_code == 200
