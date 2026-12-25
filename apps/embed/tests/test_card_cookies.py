"""The rating card reads and sets no cookie (issue #96, ADR 0140).

The card sits on other websites. A browser may still send OPEN's cookies
with it, and the session middleware would then refresh, expire, or delete
a session on a page view the player never made. Made-up data only.
"""

import time
from datetime import timedelta

import pytest
from django.conf import settings
from django.contrib.sessions.models import Session
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.utils import timezone

from apps.accounts.sessions import SESSION_SEEN_KEY
from apps.embed.middleware import EmbedCookiesMiddleware
from apps.embed.tests.cards import card_url, path_of, shown_player

pytestmark = pytest.mark.django_db

# Any route outside /embed/.
OTHER = "/api/v1/openapi.json"


def _due_for_refresh(client: Client) -> int:
    """Move the session's last seen time back, so the next request outside
    ``/embed/`` refreshes it. Returns that time."""
    seen = int(time.time()) - 2 * settings.SESSION_SEEN_REFRESH_SECONDS
    session = client.session
    session[SESSION_SEEN_KEY] = seen
    session.save()
    return seen


def _stored_seen(client: Client) -> int:
    key = client.cookies[settings.SESSION_COOKIE_NAME].value
    return int(Session.objects.get(session_key=key).get_decoded()[SESSION_SEEN_KEY])


def test_a_signed_in_session_is_neither_read_nor_refreshed(user_client: Client) -> None:
    seen = _due_for_refresh(user_client)
    url = card_url(shown_player().public_code)

    response = user_client.get(url)

    assert not response.cookies
    assert _stored_seen(user_client) == seen
    assert response["Vary"] == "Sec-Fetch-Dest"
    assert response.content == Client().get(url).content
    # The same session on any other route is refreshed.
    assert user_client.get(OTHER).cookies
    assert _stored_seen(user_client) > seen


def test_an_expired_session_is_left_alone(user_client: Client) -> None:
    _due_for_refresh(user_client)
    key = user_client.cookies[settings.SESSION_COOKIE_NAME].value
    Session.objects.filter(session_key=key).update(
        expire_date=timezone.now() - timedelta(days=1)
    )

    response = user_client.get(card_url("zzz"))

    assert not response.cookies
    assert Session.objects.filter(session_key=key).exists()


@pytest.mark.parametrize(
    "path", [path_of("zzz"), "/embed/v1/players/zzz/card", "/embed/v1/nothing-here"]
)
def test_an_unknown_session_id_is_not_deleted(path: str) -> None:
    client = Client()
    client.cookies[settings.SESSION_COOKIE_NAME] = "not-a-session"
    client.cookies[settings.CSRF_COOKIE_NAME] = "not-a-token"

    assert not client.get(path).cookies
    # Any other route expires it.
    assert client.get(OTHER).cookies


def test_a_browser_with_no_cookie_gets_none() -> None:
    assert not Client().get(card_url("zzz")).cookies


def _through(path: str) -> tuple[HttpRequest, HttpResponse]:
    def view(request: HttpRequest) -> HttpResponse:
        return HttpResponse(headers={"Vary": "Origin, Cookie"})

    request = RequestFactory().get(path, HTTP_COOKIE="sessionid=made-up")
    response = EmbedCookiesMiddleware(view)(request)
    assert isinstance(response, HttpResponse)
    return request, response


def test_the_middleware_takes_the_cookies_off_embed_paths_only() -> None:
    request, response = _through("/embed/v1/anything")
    assert request.COOKIES == {}
    assert "HTTP_COOKIE" not in request.META
    assert response["Vary"] == "Origin"

    for path in ("/api/v1/me/player", "/embedded", "/x/embed/"):
        request, response = _through(path)
        assert request.COOKIES == {"sessionid": "made-up"}
        assert response["Vary"] == "Origin, Cookie"


def test_it_comes_right_before_the_session_middleware() -> None:
    order = settings.MIDDLEWARE

    assert order.index("apps.embed.middleware.EmbedCookiesMiddleware") + 1 == (
        order.index("django.contrib.sessions.middleware.SessionMiddleware")
    )
