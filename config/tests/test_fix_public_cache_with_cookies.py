"""A response that sets or deletes a cookie is never publicly cacheable (#578).

The OpenAPI document is `Cache-Control: public`, but middleware may still
add a cookie to it: the session lifetime refresh re-sends a signed-in
session's cookie, and the session middleware expires an unknown one. A
shared cache must never store and replay either to another caller.
"""

import time

import pytest
from django.conf import settings
from django.test import Client

from apps.accounts.sessions import SESSION_SEEN_KEY

URL = "/api/v1/openapi.json"


@pytest.mark.django_db
def test_a_refreshed_session_cookie_is_not_public(user_client: Client) -> None:
    session = user_client.session
    session[SESSION_SEEN_KEY] = int(time.time()) - 2 * 3600
    session.save()

    response = user_client.get(URL)

    assert response.status_code == 200
    assert response.cookies, "the refresh should re-send the session cookie"
    assert "public" not in response["Cache-Control"]
    assert "private" in response["Cache-Control"]


@pytest.mark.django_db
def test_an_expired_junk_cookie_is_not_public() -> None:
    client = Client()
    client.cookies[settings.SESSION_COOKIE_NAME] = "not-a-session"

    response = client.get(URL)

    assert response.cookies
    assert "public" not in response["Cache-Control"]


@pytest.mark.django_db
def test_a_304_with_a_cookie_is_not_public() -> None:
    etag = Client().get(URL)["ETag"]
    client = Client()
    client.cookies[settings.SESSION_COOKIE_NAME] = "not-a-session"

    response = client.get(URL, HTTP_IF_NONE_MATCH=etag)

    assert response.status_code == 304
    assert response.cookies
    assert "public" not in response["Cache-Control"]


def test_a_response_without_cookies_stays_public() -> None:
    response = Client().get(URL)

    assert not response.cookies
    assert response["Cache-Control"] == "public, max-age=300"
