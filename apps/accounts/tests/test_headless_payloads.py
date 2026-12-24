"""What allauth's headless API exposes (issue #30).

The user object carries no row id (CLAUDE.md, Public identifiers), social
login lists only the installed providers (#176), and allauth's own OpenAPI
document is served.
"""

import json

import pytest
from django.conf import settings
from django.test import Client

from apps.accounts.headless_adapter import HeadlessAdapter
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    login,
    post,
    signup,
    verify_from_last_mail,
)

pytestmark = pytest.mark.django_db

EMAIL = "payload.player@example.org"


def test_login_user_payload_has_no_row_id() -> None:
    signup(Client(), APP, EMAIL)
    verify_from_last_mail(Client(), APP)

    user = login(Client(), APP, EMAIL).json()["data"]["user"]

    assert "id" not in user
    assert "username" not in user
    assert user["email"] == EMAIL
    assert user["has_usable_password"] is True


def test_user_dataclass_has_no_id_field() -> None:
    fields = HeadlessAdapter().get_user_dataclass().__dataclass_fields__

    assert "id" not in fields
    assert "username" not in fields


def test_served_spec_user_schema_has_no_id() -> None:
    response = Client().get("/_allauth/openapi.json")

    assert response.status_code == 200
    spec = response.json()
    assert "id" not in spec["components"]["schemas"]["User"]["properties"]
    assert "/_allauth/{client}/v1/auth/login" in spec["paths"]


def test_spec_page_is_served() -> None:
    assert Client().get("/_allauth/openapi.html").status_code == 200


def test_mfa_user_sessions_and_social_login_are_installed() -> None:
    # User sessions list a player's sessions (#100, ADR 0047). Social login
    # is installed with every provider off by default (#176, ADR 0151,
    # apps/accounts/tests/test_social_setup.py).
    assert "allauth.mfa" in settings.INSTALLED_APPS
    assert "allauth.usersessions" in settings.INSTALLED_APPS
    assert "allauth.socialaccount" in settings.INSTALLED_APPS


def test_config_lists_the_installed_providers_and_email_login() -> None:
    data = Client().get(f"{BROWSER}/config").json()["data"]

    # Only the tests' dummy provider: every other provider is off by default
    # (#176, #177).
    assert [p["id"] for p in data["socialaccount"]["providers"]] == ["dummy"]
    assert data["account"]["login_methods"] == ["email"]


def test_config_offers_totp_recovery_codes_and_passkeys() -> None:
    data = Client().get(f"{BROWSER}/config").json()["data"]

    assert sorted(data["mfa"]["supported_types"]) == [
        "recovery_codes",
        "totp",
        "webauthn",
    ]
    assert data["mfa"]["passkey_login_enabled"] is True


def test_served_spec_lists_the_mfa_endpoints() -> None:
    paths = Client().get("/_allauth/openapi.json").json()["paths"]

    assert "/_allauth/{client}/v1/auth/2fa/authenticate" in paths
    assert "/_allauth/{client}/v1/auth/2fa/reauthenticate" in paths
    assert "/_allauth/{client}/v1/account/authenticators/totp" in paths
    assert "/_allauth/{client}/v1/account/authenticators/recovery-codes" in paths
    assert "/_allauth/{client}/v1/account/authenticators/webauthn" in paths
    assert "/_allauth/{client}/v1/account/authenticators" in paths
    assert "/_allauth/{client}/v1/auth/webauthn/authenticate" in paths
    assert "/_allauth/{client}/v1/auth/webauthn/reauthenticate" in paths
    assert "/_allauth/{client}/v1/auth/webauthn/login" in paths
    # Passkey signup stays off (#117).
    assert "/_allauth/{client}/v1/auth/webauthn/signup" not in paths


def test_served_spec_names_passkeys_by_string_ids() -> None:
    spec = Client().get("/_allauth/openapi.json").json()

    assert spec["components"]["schemas"]["AuthenticatorID"]["type"] == "string"
    assert "123" not in json.dumps(spec["components"]["schemas"]["AuthenticatorID"])


def test_provider_redirect_is_not_found_on_the_app_client() -> None:
    # Social login is served on the browser client only (#176, ADR 0151).
    response = post(
        Client(),
        f"{APP}/auth/provider/redirect",
        {"provider": "dummy", "callback_url": "/", "process": "login"},
    )

    assert response.status_code == 404


def test_no_server_rendered_account_pages() -> None:
    assert Client().get("/accounts/login/").status_code == 404
