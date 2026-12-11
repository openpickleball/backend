"""The API reference page at /api/v1/docs (#578).

It runs django-ninja's bundled Swagger UI from the static files under the
Content Security Policy (ADR 0040): no other host, no inline script, and
its settings in one JSON block that swagger-ui-init.js reads.
"""

import json

import pytest
from django.templatetags.static import static
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import Settings

from config.tests.test_allauth_spec_page import SETTINGS_TYPE, _Assets

PAGE = "/api/v1/docs"
DOCUMENT = "/api/v1/openapi.json"


def _page(client: Client) -> tuple[str, _Assets]:
    response = client.get(PAGE)
    assert response.status_code == 200
    html = response.content.decode()
    parser = _Assets()
    parser.feed(html)
    return html, parser


def test_the_page_is_titled(client: Client) -> None:
    html, _ = _page(client)

    assert "<title>OPEN API reference</title>" in html


def test_every_script_is_a_same_origin_static_file(client: Client) -> None:
    _, page = _page(client)

    assert [script.get("src") for script in page.scripts if script.get("src")] == [
        static("ninja/swagger-ui-bundle.js"),
        static("ninja/swagger-ui-init.js"),
    ]


def test_every_stylesheet_is_a_same_origin_static_file(client: Client) -> None:
    _, page = _page(client)
    stylesheets = [
        link.get("href") for link in page.links if link.get("rel") == "stylesheet"
    ]

    assert stylesheets == [static("ninja/swagger-ui.css")]
    for link in page.links:
        assert str(link.get("href")).startswith(static("ninja/"))


def test_no_inline_script_runs(client: Client) -> None:
    _, page = _page(client)

    assert [kind for kind, _ in page.inline] == [SETTINGS_TYPE]
    assert [s.get("id") for s in page.scripts if not s.get("src")] == [
        "swagger-settings"
    ]


def test_production_settings_allow_get_only(client: Client, settings: Settings) -> None:
    settings.DEBUG = False
    settings.OPEN_SANDBOX = False
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
    _, page = _page(client)
    data = json.loads(page.inline[0][1])

    assert data["url"] == DOCUMENT
    assert data["supportedSubmitMethods"] == ["get"]
    assert data["docExpansion"] == "none"
    assert data["filter"] is True
    assert "persistAuthorization" not in data


def test_debug_settings_allow_every_method(client: Client, settings: Settings) -> None:
    settings.DEBUG = True
    _, page = _page(client)
    data = json.loads(page.inline[0][1])

    assert data["url"] == DOCUMENT
    assert "supportedSubmitMethods" not in data
    assert "persistAuthorization" not in data


@pytest.mark.parametrize("path", [PAGE, "/_allauth/openapi.html"])
def test_the_policy_is_unchanged(client: Client, path: str) -> None:
    response = client.get(path)
    header = response.headers.get("Content-Security-Policy") or response.headers.get(
        "Content-Security-Policy-Report-Only"
    )

    assert header
    assert "unsafe" not in header
    assert "script-src 'self'" in header


def test_the_account_page_uses_the_same_settings(
    client: Client, settings: Settings
) -> None:
    settings.DEBUG = False
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
    response = client.get("/_allauth/openapi.html")
    html = response.content.decode()
    page = _Assets()
    page.feed(html)
    data = json.loads(page.inline[0][1])

    assert "<title>OPEN account API reference</title>" in html
    assert data["url"] == reverse("headless:openapi_json")
    assert data["supportedSubmitMethods"] == ["get"]
    assert "persistAuthorization" not in data
