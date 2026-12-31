"""Credentials or a resource nobody can read are refused, never a 500 (#942).

django-oauth-toolkit read a Basic header with the charset that a body
parameter named ``encoding`` asked for, and failed on one Python does not
know. It also failed on a Basic value outside ASCII, and on a
``resource`` that ``urlsplit`` cannot parse. The client is now not
authenticated, whatever ``encoding`` says, and the resource is not valid.
Nothing is stored or ended. Made-up data only.
"""

import base64
from typing import Any

import pytest
from django.test import Client

from apps.partners.models import PartnerApplication
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    AccessToken,
    Grant,
    RefreshToken,
    live_tokens,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    assistant_application,
    linking_application,
)
from apps.partners.tests.linking_flow import TOKEN_URL, basic_auth

pytestmark = pytest.mark.django_db

ENCODINGS = ["\x00", "nope", "", "utf-16", "base64", "idna"]
NOT_ASCII = ["Basic \u00e9\u00e9\u00e9\u00e9", "Basic bWFkZS11cDp4\u00ff"]
# urlsplit raises ValueError for each.
UNPARSEABLE = ["https://[", "https://[x]/", "https://a\u2100b.com/"]
CLIENT_CREDENTIALS = {"grant_type": "client_credentials", "scope": "ratings:read"}


def _send(url: str, data: dict[str, Any], authorization: str | None = None) -> Any:
    headers = {} if authorization is None else {"Authorization": authorization}
    return Client(raise_request_exception=False).post(url, data, headers=headers)


def _rows() -> list[Any]:
    return [
        list(model.objects.order_by("pk").values())
        for model in (Grant, AccessToken, RefreshToken)
    ]


def _refused_client(response: Any) -> None:
    assert response.status_code == 401
    assert response.json()["error"] == "invalid_client"


@pytest.mark.parametrize("encoding", ENCODINGS)
@pytest.mark.parametrize("url", [TOKEN_URL, REVOKE_URL])
def test_wrong_credentials_are_refused_whatever_encoding_says(
    url: str, encoding: str
) -> None:
    application = linking_application()
    _, live = stored_tokens(application, "ratings:read")
    before = _rows()
    data = {**CLIENT_CREDENTIALS, "token": live, "encoding": encoding}

    _refused_client(_send(url, data, basic_auth("made-up", "x")))
    _refused_client(_send(url, data, basic_auth(application.client_id, "x")))

    assert _rows() == before


@pytest.mark.parametrize("header", NOT_ASCII)
@pytest.mark.parametrize("url", [TOKEN_URL, REVOKE_URL])
def test_a_basic_value_outside_ascii_authenticates_nobody(
    url: str, header: str
) -> None:
    application = linking_application()
    _, live = stored_tokens(application, "ratings:read")
    before = _rows()

    _refused_client(_send(url, {**CLIENT_CREDENTIALS, "token": live}, header))

    assert _rows() == before


@pytest.mark.parametrize("encoding", [None, *ENCODINGS])
def test_correct_credentials_are_read_as_utf_8_whatever_encoding_says(
    encoding: str | None,
) -> None:
    application = linking_application()
    extra = {} if encoding is None else {"encoding": encoding}
    authorization = basic_auth(application.client_id)

    issued = _send(TOKEN_URL, {**CLIENT_CREDENTIALS, **extra}, authorization)

    assert issued.status_code == 200, issued.content
    assert live_tokens(application) == 1
    revoke = {"token": issued.json()["access_token"], **extra}
    assert _send(REVOKE_URL, revoke, authorization).status_code == 200
    assert live_tokens(application) == 0


def test_the_encoding_parameter_never_makes_other_bytes_the_credentials() -> None:
    application = linking_application()
    pair = f"{application.client_id}:{LINKING_SECRET}".encode("utf-16")
    header = f"Basic {base64.b64encode(pair).decode('ascii')}"

    _refused_client(
        _send(TOKEN_URL, {**CLIENT_CREDENTIALS, "encoding": "utf-16"}, header)
    )
    assert _rows() == [[], [], []]


def _form(kind: str, form: str, application: PartnerApplication) -> dict[str, Any]:
    client = {"client_id": application.client_id}
    if kind == "platform":
        client["client_secret"] = LINKING_SECRET
    scope = "ratings:read" if kind == "platform" else "players:read"
    if form == "client_credentials":
        return {**client, **CLIENT_CREDENTIALS}
    if form == "refresh_token":
        _, live = stored_tokens(application, scope)
        return {**client, "grant_type": form, "refresh_token": live}
    code, verifier = stored_code(application, scope)
    return {
        **client,
        "grant_type": form,
        "code": code,
        "redirect_uri": LINKING_REDIRECT_URI,
        "code_verifier": verifier,
    }


@pytest.mark.parametrize("resource", UNPARSEABLE)
@pytest.mark.parametrize("among_others", [False, True])
@pytest.mark.parametrize(
    ("kind", "form"),
    [
        ("assistant", "authorization_code"),
        ("assistant", "refresh_token"),
        ("platform", "authorization_code"),
        ("platform", "refresh_token"),
        ("platform", "client_credentials"),
    ],
)
def test_a_resource_that_cannot_be_parsed_is_not_valid(
    kind: str, form: str, among_others: bool, resource: str
) -> None:
    application = (
        assistant_application() if kind == "assistant" else linking_application()
    )
    data = _form(kind, form, application)
    before = _rows()
    sent = ["https://api.example.com/", resource] if among_others else resource

    response = _send(TOKEN_URL, {**data, "resource": sent})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_target"
    # Fixed text, true of a NUL too, which never repeats the value.
    assert resource not in response.json()["error_description"]
    assert "NUL" not in response.json()["error_description"]
    assert _rows() == before
