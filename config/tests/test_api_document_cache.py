"""The OpenAPI document is built once per process and cached (#578).

It changes only on deploy, so it is served with a strong ETag and a
public Cache-Control, and a matching If-None-Match gets a 304. It is
the same for every caller, signed in or not.
"""

import hashlib
from typing import Any

import pytest
from django.test import Client
from django.urls import resolve
from pytest_django.fixtures import Settings

from config.api import api
from config.api_docs import DOCUMENT_MAX_AGE, clear_document_cache, openapi_json

URL = "/api/v1/openapi.json"


def _etag(body: bytes) -> str:
    return '"' + hashlib.sha256(body).hexdigest() + '"'


def test_the_url_reaches_opens_view() -> None:
    assert resolve(URL).func.func is openapi_json  # type: ignore[attr-defined]


def test_the_document_has_a_strong_etag(client: Client) -> None:
    response = client.get(URL)

    assert response.status_code == 200
    assert response["ETag"] == _etag(response.content)
    assert not response["ETag"].startswith("W/")


def test_the_document_is_publicly_cacheable(client: Client) -> None:
    response = client.get(URL)

    assert DOCUMENT_MAX_AGE == 300
    assert response["Cache-Control"] == "public, max-age=300"
    assert response["Content-Type"].startswith("application/json")


@pytest.mark.parametrize(
    "header",
    [
        "{etag}",
        "W/{etag}",
        '"stale", {etag}',
        "*",
    ],
)
def test_a_matching_if_none_match_gets_304(client: Client, header: str) -> None:
    etag = client.get(URL)["ETag"]

    response = client.get(URL, HTTP_IF_NONE_MATCH=header.format(etag=etag))

    assert response.status_code == 304
    assert response.content == b""
    assert response["ETag"] == etag
    assert response["Cache-Control"] == "public, max-age=300"


def test_a_stale_if_none_match_gets_the_document(client: Client) -> None:
    response = client.get(URL, HTTP_IF_NONE_MATCH='"stale"')

    assert response.status_code == 200
    assert response.content


def test_head_is_allowed(client: Client) -> None:
    response = client.head(URL)

    assert response.status_code == 200
    assert response["ETag"] == client.get(URL)["ETag"]


def test_post_is_refused(client: Client) -> None:
    assert client.post(URL).status_code == 405


@pytest.mark.django_db
def test_signed_in_and_anonymous_callers_get_the_same_bytes(
    user_client: Client,
) -> None:
    # A separate client: user_client is the client fixture, signed in.
    anonymous = Client().get(URL)
    signed_in = user_client.get(URL)

    assert signed_in.content == anonymous.content
    assert signed_in["ETag"] == anonymous["ETag"]
    assert not anonymous.cookies
    assert not signed_in.cookies


@pytest.mark.django_db
def test_a_junk_session_cookie_changes_nothing(client: Client) -> None:
    plain = client.get(URL)
    client.cookies["sessionid"] = "not-a-session"

    response = client.get(URL)

    assert response.content == plain.content
    assert response["ETag"] == plain["ETag"]
    # Django's session middleware expires a cookie with no session, on
    # every path; it sets no other cookie.
    assert set(response.cookies) == {"sessionid"}
    assert response.cookies["sessionid"].value == ""


def test_the_document_is_built_once(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_document_cache()
    calls: list[int] = []
    original = api.get_openapi_schema

    def counted(**kwargs: Any) -> Any:
        calls.append(1)
        return original(**kwargs)

    monkeypatch.setattr(api, "get_openapi_schema", counted)

    first = client.get(URL)
    second = client.get(URL)

    assert len(calls) == 1
    assert first.content == second.content


def test_a_settings_change_rebuilds_it(client: Client, settings: Settings) -> None:
    settings.BACKEND_URL = "https://api.example.org"
    before = client.get(URL)

    settings.BACKEND_URL = "https://other.example.org"
    after = client.get(URL)

    assert before["ETag"] != after["ETag"]
    assert after.json()["servers"] == [{"url": "https://other.example.org"}]


def test_the_body_is_what_ninja_renders(client: Client) -> None:
    from ninja.responses import Response

    expected = Response(api.get_openapi_schema()).content

    assert client.get(URL).content == expected


def test_the_docs_decorator_wraps_the_document_view() -> None:
    import uuid
    from functools import partial

    from django.http import HttpRequest, HttpResponse

    from config.api import OpenNinjaAPI

    wrapped: list[object] = []

    def decorator(view: Any) -> Any:
        def inner(request: HttpRequest, **kwargs: Any) -> HttpResponse:
            response: HttpResponse = view(request, **kwargs)
            return response

        wrapped.append(view)
        return inner

    decorated = OpenNinjaAPI(
        urls_namespace=f"test-{uuid.uuid4().hex}", docs_decorator=decorator
    )
    urls = decorated.urls[0]
    document = next(u for u in urls if getattr(u, "name", None) == "openapi-json")

    assert any(
        isinstance(view, partial) and view.func is openapi_json for view in wrapped
    )
    assert not isinstance(document.callback, partial)
