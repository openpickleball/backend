"""allauth's OpenAPI document, with OPEN's account security changes (#100).

The session list and end use opaque string ids. Login and the MFA login
stage document the app client's ``X-Device-Token`` header, sent and
returned, and login documents its 429. The password rules list the
breached password code. Changing an address and setting a first password
document allauth's reauthentication 401 (#427), and adding an address
describes it for an Account with two-factor on (#464).
"""

from typing import Any

import pytest
from django.test import override_settings

from apps.accounts.openapi import open_schema

LOGIN = "/_allauth/{client}/v1/auth/login"
MFA_LOGIN = "/_allauth/{client}/v1/auth/2fa/authenticate"
PASSWORD_CHECK = "/_allauth/{client}/v1/auth/signup/password-check"
REAUTHENTICATION_401 = {
    "$ref": "#/components/responses/AuthenticationOrReauthentication"
}


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return open_schema()


def test_sessions_are_listed_and_ended_by_string_ids(spec: dict[str, Any]) -> None:
    schemas = spec["components"]["schemas"]

    assert schemas["Session"]["properties"]["id"]["type"] == "string"
    assert schemas["EndSessions"]["properties"]["sessions"]["items"]["type"] == "string"


@pytest.mark.parametrize("path", [LOGIN, MFA_LOGIN])
def test_the_device_token_is_documented(spec: dict[str, Any], path: str) -> None:
    operation = spec["paths"][path]["post"]

    [header] = [p for p in operation["parameters"] if p.get("name") == "X-Device-Token"]
    assert header["in"] == "header"
    assert header["required"] is False
    assert "X-Device-Token" in operation["responses"]["200"]["headers"]


@pytest.mark.parametrize(
    "path",
    [
        LOGIN,
        MFA_LOGIN,
        "/_allauth/{client}/v1/auth/reauthenticate",
        "/_allauth/{client}/v1/auth/2fa/reauthenticate",
        "/_allauth/{client}/v1/auth/webauthn/authenticate",
        "/_allauth/{client}/v1/auth/webauthn/reauthenticate",
    ],
)
def test_the_lockout_429_is_documented(spec: dict[str, Any], path: str) -> None:
    responses = spec["paths"][path]["post"]["responses"]

    assert responses["429"] == {"$ref": "#/components/responses/TooManyRequests"}


@pytest.mark.parametrize(
    ("endpoint", "method"),
    [
        ("account/authenticators/totp", "post"),
        ("account/authenticators/totp", "delete"),
        ("account/authenticators/recovery-codes", "post"),
        ("account/authenticators/webauthn", "post"),
        ("account/authenticators/webauthn", "delete"),
        ("account/providers", "delete"),
    ],
)
def test_the_limit_on_sign_in_changes_is_documented(
    spec: dict[str, Any], endpoint: str, method: str
) -> None:
    operation = spec["paths"][f"/_allauth/{{client}}/v1/{endpoint}"][method]

    assert operation["responses"]["429"] == {
        "$ref": "#/components/responses/TooManyRequests"
    }


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("client", ["{client}", "browser"])
def test_the_passkey_step_documents_the_401_for_no_waiting_login(
    client: str, method: str
) -> None:
    """As the code step does: no login waits, or the password changed
    since it began (#801, #466)."""
    clients = ("app", "browser") if client == "{client}" else (client,)
    with override_settings(HEADLESS_CLIENTS=clients):
        paths = open_schema()["paths"]
    step = paths[f"/_allauth/{client}/v1/auth/webauthn/authenticate"][method]
    code_step = paths[f"/_allauth/{client}/v1/auth/2fa/authenticate"]["post"]

    assert step["responses"]["401"] == code_step["responses"]["401"]


def test_the_password_check_lists_the_breached_code(spec: dict[str, Any]) -> None:
    assert "password_breached" in spec["paths"][PASSWORD_CHECK]["post"]["description"]


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/_allauth/{client}/v1/account/email", "patch"),
        ("/_allauth/{client}/v1/account/email", "delete"),
        ("/_allauth/{client}/v1/account/password/change", "post"),
    ],
)
def test_the_reauthentication_401_is_documented(
    spec: dict[str, Any], path: str, method: str
) -> None:
    """Each needs a recent reauthentication (#427)."""
    responses = spec["paths"][path][method]["responses"]

    assert responses["401"] == REAUTHENTICATION_401


@override_settings(HEADLESS_CLIENTS=("app",))
@pytest.mark.parametrize(
    ("endpoint", "method"),
    [("account/email", "patch"), ("account/email", "delete")],
)
def test_one_client_documents_the_reauthentication_401(
    endpoint: str, method: str
) -> None:
    spec = open_schema()

    responses = spec["paths"][f"/_allauth/app/v1/{endpoint}"][method]["responses"]

    assert responses["401"] == REAUTHENTICATION_401


@pytest.mark.parametrize("pinned", [False, True])
def test_adding_an_address_documents_the_two_factor_401(pinned: bool) -> None:
    """#464, ADR 0105: an Account with two-factor on needs a two-factor
    reauthentication to add an address, and the 401 says so."""
    if pinned:
        with override_settings(HEADLESS_CLIENTS=("app",)):
            spec = open_schema()
        path = "/_allauth/app/v1/account/email"
    else:
        spec = open_schema()
        path = "/_allauth/{client}/v1/account/email"

    unauthorized = spec["paths"][path]["post"]["responses"]["401"]

    allauths = spec["components"]["responses"]["AuthenticationOrReauthentication"]
    assert unauthorized["content"] == allauths["content"]
    assert "mfa_reauthenticate" in unauthorized["description"]
    assert "two-factor" in unauthorized["description"]
    # allauth's shared response itself is unchanged.
    assert "mfa_reauthenticate" not in allauths["description"]


@pytest.mark.parametrize(
    ("endpoint", "method"),
    [
        ("account/authenticators/totp", "post"),
        ("account/authenticators/totp", "delete"),
        ("account/authenticators/recovery-codes", "post"),
        ("account/authenticators/webauthn", "get"),
        ("account/authenticators/webauthn", "post"),
        ("account/authenticators/webauthn", "delete"),
    ],
)
def test_two_factor_changes_document_the_two_factor_401(
    spec: dict[str, Any], endpoint: str, method: str
) -> None:
    """#464, ADR 0105: for an Account with two-factor on, each change to
    its methods needs a two-factor reauthentication."""
    operation = spec["paths"][f"/_allauth/{{client}}/v1/{endpoint}"][method]

    unauthorized = operation["responses"]["401"]

    allauths = spec["components"]["responses"]["ReauthenticationRequired"]
    assert unauthorized["content"] == allauths["content"]
    assert "mfa_reauthenticate" in unauthorized["description"]
    assert "two-factor" in unauthorized["description"]


def test_a_passkey_rename_keeps_allauths_401(spec: dict[str, Any]) -> None:
    operation = spec["paths"]["/_allauth/{client}/v1/account/authenticators/webauthn"]

    assert operation["put"]["responses"]["401"] == {
        "$ref": "#/components/responses/ReauthenticationRequired"
    }


def test_viewing_unseen_codes_documents_the_two_factor_401(
    spec: dict[str, Any],
) -> None:
    """#464, ADR 0105: unseen codes older than the timeout need a TOTP or
    passkey reauthentication."""
    path = "/_allauth/{client}/v1/account/authenticators/recovery-codes"

    unauthorized = spec["paths"][path]["get"]["responses"]["401"]

    allauths = spec["components"]["responses"]["ReauthenticationRequired"]
    assert unauthorized["content"] == allauths["content"]
    assert "mfa_reauthenticate" in unauthorized["description"]
    assert "not been viewed" in unauthorized["description"]
