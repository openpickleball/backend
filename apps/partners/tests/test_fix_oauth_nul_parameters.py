"""A NUL in an OAuth parameter is an unknown value, never a 500 (#942).

Postgres takes no NUL in text, so a value that reached a query raw failed
there. An AI assistant sends no secret, so anyone could make the token
endpoint fail with its public client id. Every parameter of the token,
revoke, and authorize endpoints now gets the answer an unknown value of
it gets, and nothing is stored or ended. Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.assistant_flow import (
    REVOKE_URL,
    AccessToken,
    Grant,
    RefreshToken,
    stored_code,
    stored_tokens,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    assistant_application,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    TOKEN_URL,
    authorize_url,
    basic_auth,
    signed_in,
)

pytestmark = pytest.mark.django_db

UNKNOWN = "made-up-unknown"
NULS = ["\x00", "\x00made-up", "made-up\x00unknown"]
SCOPES = {"assistant": "players:read", "platform": "ratings:read"}


def _application(kind: str) -> PartnerApplication:
    return assistant_application() if kind == "assistant" else linking_application()


def _send(url: str, data: dict[str, str], authorization: str | None = None) -> Any:
    headers = {} if authorization is None else {"Authorization": authorization}
    return Client(raise_request_exception=False).post(url, data, headers=headers)


def _rows() -> list[Any]:
    """Every code, token, and pending request, with what ends one."""
    return [
        list(Grant.objects.order_by("pk").values()),
        list(AccessToken.objects.order_by("pk").values()),
        list(RefreshToken.objects.order_by("pk").values()),
        list(LinkRequest.objects.order_by("pk").values()),
    ]


def _answer(response: Any) -> tuple[int, bytes, str | None]:
    return (response.status_code, response.content, response.headers.get("Location"))


def _forms(kind: str, application: PartnerApplication) -> dict[str, dict[str, str]]:
    """A request of each kind that would work, by its grant type, and one
    to the revoke endpoint."""
    code, verifier = stored_code(application, SCOPES[kind])
    _, live = stored_tokens(application, SCOPES[kind])
    client = {"client_id": application.client_id}
    if kind == "platform":
        client["client_secret"] = LINKING_SECRET
    else:
        client["resource"] = ASSISTANT_RESOURCE
    return {
        "authorization_code": {
            **client,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": LINKING_REDIRECT_URI,
            "code_verifier": verifier,
        },
        "refresh_token": {
            **client,
            "grant_type": "refresh_token",
            "refresh_token": live,
        },
        "client_credentials": {
            **client,
            "grant_type": "client_credentials",
            "scope": "ratings:read",
        },
        "revoke": {**client, "token": live},
    }


FORM_CASES = [
    ("authorization_code", "client_id"),
    ("authorization_code", "code"),
    ("authorization_code", "redirect_uri"),
    ("authorization_code", "code_verifier"),
    ("authorization_code", "grant_type"),
    ("refresh_token", "client_id"),
    ("refresh_token", "refresh_token"),
    ("refresh_token", "scope"),
    ("client_credentials", "client_id"),
    ("client_credentials", "scope"),
    ("revoke", "client_id"),
    ("revoke", "token"),
]


@pytest.mark.parametrize("nul", NULS)
@pytest.mark.parametrize("kind", ["assistant", "platform"])
@pytest.mark.parametrize(("form", "name"), FORM_CASES)
def test_a_form_parameter_with_a_nul_is_an_unknown_value(
    form: str, name: str, kind: str, nul: str
) -> None:
    data = _forms(kind, _application(kind))[form]
    url = REVOKE_URL if form == "revoke" else TOKEN_URL
    before = _rows()
    expected = _answer(_send(url, {**data, name: UNKNOWN}))
    assert expected[0] < 500
    assert _rows() == before

    response = _send(url, {**data, name: nul})

    assert _answer(response) == expected
    assert _rows() == before


@pytest.mark.parametrize("nul", NULS)
@pytest.mark.parametrize("form", ["authorization_code", "refresh_token", "revoke"])
def test_a_basic_header_with_a_nul_names_an_unknown_client(form: str, nul: str) -> None:
    data = _forms("platform", linking_application())[form]
    del data["client_id"], data["client_secret"]
    url = REVOKE_URL if form == "revoke" else TOKEN_URL
    before = _rows()
    expected = _answer(_send(url, data, basic_auth(UNKNOWN)))
    assert expected[0] == 401

    for client_id in (nul, nul.replace("\x00", "%00")):
        response = _send(url, data, basic_auth(client_id))
        assert _answer(response) == expected
    assert _rows() == before


@pytest.mark.parametrize("nul", NULS)
@pytest.mark.parametrize("kind", ["assistant", "platform"])
@pytest.mark.parametrize("form", ["authorization_code", "refresh_token"])
def test_a_resource_with_a_nul_is_no_valid_resource(
    form: str, kind: str, nul: str
) -> None:
    """It was stored with the token, so it needs its own check."""
    data = _forms(kind, _application(kind))[form]
    before = _rows()

    response = _send(TOKEN_URL, {**data, "resource": f"https://api.example.com/{nul}"})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_target"
    assert _rows() == before


@pytest.mark.parametrize("nul", NULS)
def test_a_client_credentials_resource_with_a_nul_is_no_valid_resource(
    nul: str,
) -> None:
    data = _forms("platform", linking_application())["client_credentials"]
    before = _rows()

    response = _send(TOKEN_URL, {**data, "resource": f"https://api.example.com/{nul}"})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_target"
    assert _rows() == before


@pytest.mark.parametrize("nul", NULS)
@pytest.mark.parametrize("kind", ["assistant", "platform"])
@pytest.mark.parametrize(
    "name",
    ["client_id", "redirect_uri", "scope", "response_type", "code_challenge"],
)
def test_an_authorize_parameter_with_a_nul_is_an_unknown_value(
    name: str, kind: str, nul: str
) -> None:
    application = _application(kind)
    browser = signed_in(UserFactory.create())
    browser.raise_request_exception = False
    values = {"scope": SCOPES[kind]}
    before = _rows()
    unknown = authorize_url(application, **{**values, name: UNKNOWN})
    expected = _answer(browser.get(unknown))
    assert expected[0] in (302, 400)

    response = browser.get(authorize_url(application, **{**values, name: nul}))

    assert _answer(response) == expected
    assert _rows() == before


@pytest.mark.parametrize("missing", ["response_type", "scope", "code_challenge"])
def test_authorize_with_a_nul_client_id_and_another_fault_is_the_fixed_page(
    missing: str,
) -> None:
    """The refusal looks the client up again, so it is checked too."""
    browser = Client(raise_request_exception=False)
    url = authorize_url(
        linking_application(),
        **{"scope": "ratings:read", "client_id": "a\x00b", missing: None},
    )

    response = browser.get(url)

    assert response.status_code == 400
    assert "Location" not in response.headers


@pytest.mark.parametrize("kind", ["assistant", "platform"])
@pytest.mark.parametrize("form", ["authorization_code", "refresh_token", "revoke"])
@pytest.mark.parametrize(
    "name",
    [
        "client_secret",
        "token_type_hint",
        "username",
        "password",
        "device_code",
        "nonce",
        "state",
    ],
)
def test_no_other_form_parameter_with_a_nul_is_a_500(
    name: str, form: str, kind: str
) -> None:
    data = _forms(kind, _application(kind))[form]
    url = REVOKE_URL if form == "revoke" else TOKEN_URL

    response = _send(url, {**data, name: "made-up\x00unknown"})

    assert response.status_code == (401 if name == "client_secret" else 200)


@pytest.mark.parametrize(
    "name", ["state", "code_challenge_method", "nonce", "resource", "claims", "prompt"]
)
def test_no_other_authorize_parameter_with_a_nul_is_a_500(name: str) -> None:
    browser = signed_in(UserFactory.create())
    browser.raise_request_exception = False
    values = {"scope": "players:read", name: "https://a.example.com/\x00"}

    response = browser.get(authorize_url(assistant_application(), **values))

    assert response.status_code == 302
