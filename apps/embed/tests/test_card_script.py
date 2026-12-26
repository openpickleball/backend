"""The rating card's scripts, ``/embed/v1/card.js`` (issue #121) and
``/embed/v2/card.js`` (issue #717, ADR 0149).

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
from apps.embed.cards import TOKEN_MAX_LENGTH

FOLDER = Path(views.__file__).parent
SOURCES = {
    "/embed/v1/card.js": FOLDER / "card.js",
    "/embed/v2/card.js": FOLDER / "card_v2.js",
}

both = pytest.mark.parametrize("url", list(SOURCES))


@both
def test_it_is_the_script_as_written(url: str) -> None:
    response = Client().get(url)

    assert response.status_code == 200
    assert response["Content-Type"] == "text/javascript; charset=utf-8"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response.content == SOURCES[url].read_bytes()


@both
def test_any_cache_may_keep_it_for_an_hour(url: str) -> None:
    response = Client().get(url)

    assert response["Cache-Control"] == "public, max-age=3600"
    assert "Vary" not in response


@both
def test_a_browser_that_has_it_gets_a_304(url: str) -> None:
    etag = Client().get(url)["ETag"]

    same = Client().get(url, headers={"If-None-Match": etag})
    other = Client().get(url, headers={"If-None-Match": '"older"'})

    assert same.status_code == 304
    assert same.content == b""
    assert same["ETag"] == etag
    assert same["Cache-Control"] == "public, max-age=3600"
    assert other.status_code == 200


@both
def test_head_has_the_same_headers_and_no_body(url: str) -> None:
    get = Client().get(url)
    head = Client().head(url)

    assert head.status_code == 200
    assert head.content == b""
    for name in ("Content-Type", "Cache-Control", "ETag", "Content-Length"):
        assert head[name] == get[name]


@both
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_another_method_is_405_with_the_csrf_check_on(method: str, url: str) -> None:
    response = Client(enforce_csrf_checks=True).generic(method, url)

    assert response.status_code == 405
    assert response["Allow"] == "GET, HEAD"
    assert "Cache-Control" not in response


@both
def test_it_has_no_cors_header(url: str) -> None:
    origin = "https://club.example.org"
    with override_settings(CORS_ALLOWED_ORIGINS=[origin]):
        response = Client().get(url, HTTP_ORIGIN=origin)

    assert response.status_code == 200
    assert not [name for name in response.headers if name.startswith("Access-Control")]


@both
def test_it_refuses_framing(url: str) -> None:
    response = Client().get(url)

    assert response.status_code == 200
    assert response["X-Frame-Options"] == "DENY"


@both
@pytest.mark.django_db
def test_a_signed_in_session_is_neither_read_nor_refreshed(
    user_client: Client, url: str
) -> None:
    seen = int(time.time()) - 2 * settings.SESSION_SEEN_REFRESH_SECONDS
    session = user_client.session
    session[SESSION_SEEN_KEY] = seen
    session.save()

    response = user_client.get(url)

    assert response.status_code == 200
    assert not response.cookies
    key = user_client.cookies[settings.SESSION_COOKIE_NAME].value
    stored = Session.objects.get(session_key=key).get_decoded()
    assert stored[SESSION_SEEN_KEY] == seen
    assert response.content == Client().get(url).content


@both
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
def test_the_script_never_uses(name: str, url: str) -> None:
    assert name not in SOURCES[url].read_text()


def _style(path: Path) -> str:
    return path.read_text().split("const STYLE = `")[1].split("`;")[0]


def test_both_scripts_give_the_card_the_same_heights() -> None:
    # The browser tests measure the card in the second one only.
    old, new = (_style(path) for path in SOURCES.values())

    assert "height: 37.5em" in old
    assert old == new


def test_the_two_scripts_are_not_the_same_file() -> None:
    old, new = (Client().get(url) for url in SOURCES)

    assert old["ETag"] != new["ETag"]


def test_the_second_script_takes_every_token_open_makes() -> None:
    assert f"{{1,{TOKEN_MAX_LENGTH}}}" in SOURCES["/embed/v2/card.js"].read_text()


@pytest.mark.parametrize("count", [0, 2])
def test_the_pilot_script_needs_the_frame_title_exactly_once(count: int) -> None:
    """Raised at import, so an edit to the script cannot drop the title."""
    title = b'frame.title = "OPEN rating";'

    with pytest.raises(RuntimeError, match="frame title"):
        views._pilot_script(title * count)

    assert views._pilot_script(title) == b'frame.title = "Pilot rating from OPEN";'
