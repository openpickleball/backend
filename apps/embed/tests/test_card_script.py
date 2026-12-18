"""The rating card's script, ``/embed/v1/card.js`` (issue #121).

Any website may load it, so the answer is the same bytes for everyone and
never touches a cookie or a session. ``test_card_script_browser.py`` runs the
script itself.
"""

import time
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import Client, override_settings

from apps.accounts.sessions import SESSION_SEEN_KEY
from apps.embed import views

URL = "/embed/v1/card.js"
SOURCE = Path(views.__file__).with_name("card.js")


def test_it_is_the_script_as_written() -> None:
    response = Client().get(URL)

    assert response.status_code == 200
    assert response["Content-Type"] == "text/javascript; charset=utf-8"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response.content == SOURCE.read_bytes()


def test_any_cache_may_keep_it_for_an_hour() -> None:
    response = Client().get(URL)

    assert response["Cache-Control"] == "public, max-age=3600"
    assert "Vary" not in response


def test_a_browser_that_has_it_gets_a_304() -> None:
    etag = Client().get(URL)["ETag"]

    same = Client().get(URL, headers={"If-None-Match": etag})
    other = Client().get(URL, headers={"If-None-Match": '"older"'})

    assert same.status_code == 304
    assert same.content == b""
    assert same["ETag"] == etag
    assert same["Cache-Control"] == "public, max-age=3600"
    assert other.status_code == 200


def test_head_has_the_same_headers_and_no_body() -> None:
    get = Client().get(URL)
    head = Client().head(URL)

    assert head.status_code == 200
    assert head.content == b""
    for name in ("Content-Type", "Cache-Control", "ETag", "Content-Length"):
        assert head[name] == get[name]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_another_method_is_405_with_the_csrf_check_on(method: str) -> None:
    response = Client(enforce_csrf_checks=True).generic(method, URL)

    assert response.status_code == 405
    assert response["Allow"] == "GET, HEAD"
    assert "Cache-Control" not in response


def test_it_has_no_cors_header() -> None:
    origin = "https://club.example.org"
    with override_settings(CORS_ALLOWED_ORIGINS=[origin]):
        response = Client().get(URL, HTTP_ORIGIN=origin)

    assert response.status_code == 200
    assert not [name for name in response.headers if name.startswith("Access-Control")]


def test_it_refuses_framing() -> None:
    response = Client().get(URL)

    assert response.status_code == 200
    assert response["X-Frame-Options"] == "DENY"


@pytest.mark.django_db
def test_a_signed_in_session_is_neither_read_nor_refreshed(user_client: Client) -> None:
    seen = int(time.time()) - 2 * settings.SESSION_SEEN_REFRESH_SECONDS
    session = user_client.session
    session[SESSION_SEEN_KEY] = seen
    session.save()

    response = user_client.get(URL)

    assert response.status_code == 200
    assert not response.cookies
    key = user_client.cookies[settings.SESSION_COOKIE_NAME].value
    stored = Session.objects.get(session_key=key).get_decoded()
    assert stored[SESSION_SEEN_KEY] == seen
    assert response.content == Client().get(URL).content


@pytest.mark.parametrize(
    "name",
    [
        # Cookies and storage.
        "cookie",
        "localStorage",
        "sessionStorage",
        "indexedDB",
        "caches",
        # Requests of its own.
        "fetch",
        "XMLHttpRequest",
        "sendBeacon",
        "WebSocket",
        "EventSource",
        "import(",
        # Text read as HTML or run as code.
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "setHTML",
        "document.write",
        "DOMParser",
        "srcdoc",
        "createContextualFragment",
        "eval(",
        "Function(",
    ],
)
def test_the_script_never_uses(name: str) -> None:
    assert name not in SOURCE.read_text()
