"""Social login's shared setup (#176, ADR 0151): settings, URLs, and what
is never served.

No provider is configured in production yet, so these tests read the
production settings module itself (``config.settings``), or start it in a
subprocess, and use allauth's ``dummy`` provider, which only the test
settings install.
"""

import json

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import Client
from django.urls import NoReverseMatch, reverse

import config.settings as production
from apps.accounts.tests.headless import APP, BROWSER, browser_client, csrf_header
from config.settings import _social_provider
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

DUMMY_APP = "allauth.socialaccount.providers.dummy"


def test_socialaccount_is_installed_after_the_account_app() -> None:
    apps = production.INSTALLED_APPS

    assert apps.index("allauth.socialaccount") == (apps.index("allauth.account") + 1)


def test_production_settings_install_no_provider() -> None:
    assert production.SOCIAL_LOGIN_PROVIDER_APPS == []
    assert production.SOCIALACCOUNT_PROVIDERS == {}
    assert not [
        app
        for app in production.INSTALLED_APPS
        if app.startswith("allauth.socialaccount.providers.")
    ]


PRINT_PROVIDERS = """
import json
import django
from django.conf import settings
django.setup()
from allauth.socialaccount.providers import registry
print(json.dumps({
    "apps": [a for a in settings.INSTALLED_APPS if "providers" in a],
    "providers": [c.id for c in registry.get_class_list()],
    "configured": settings.SOCIALACCOUNT_PROVIDERS,
}))
"""


@pytest.mark.parametrize("base", [LOCAL_DEBUG, PRODUCTION_LIKE], ids=["debug", "live"])
def test_settings_start_with_no_provider(base: dict[str, str]) -> None:
    result = _run(["-c", PRINT_PROVIDERS], base)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "apps": [],
        "providers": [],
        "configured": {},
    }


def test_the_dummy_provider_is_installed_only_for_tests() -> None:
    assert DUMMY_APP in settings.INSTALLED_APPS
    assert DUMMY_APP not in production.INSTALLED_APPS
    assert settings.SOCIALACCOUNT_PROVIDERS == {"dummy": {}}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SOCIALACCOUNT_AUTO_SIGNUP", False),
        ("SOCIALACCOUNT_EMAIL_AUTHENTICATION", False),
        ("SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT", False),
        ("SOCIALACCOUNT_STORE_TOKENS", False),
        ("SOCIALACCOUNT_REAUTHENTICATION_REQUIRED", True),
        ("SOCIALACCOUNT_QUERY_EMAIL", True),
        ("SOCIALACCOUNT_EMAIL_REQUIRED", True),
        ("SOCIALACCOUNT_ADAPTER", "apps.accounts.social_adapter.SocialAccountAdapter"),
        ("ACCOUNT_EMAIL_NOTIFICATIONS", False),
    ],
)
def test_social_settings_are_pinned(name: str, value: object) -> None:
    assert getattr(production, name) == value
    assert getattr(settings, name) == value


def test_no_provider_trusts_an_email_by_setting() -> None:
    for config in settings.SOCIALACCOUNT_PROVIDERS.values():
        assert "VERIFIED_EMAIL" not in config
        for app in config.get("APPS", []):
            assert "verified_email" not in app.get("settings", {})


def test_login_error_page_is_on_the_frontend() -> None:
    assert settings.HEADLESS_FRONTEND_URLS["socialaccount_login_error"] == (
        f"{settings.FRONTEND_URL}/account/provider/callback"
    )


def test_socialaccount_str_names_the_provider_only() -> None:
    from allauth.socialaccount.models import SocialAccount

    account = SocialAccount(provider="dummy", uid="made-up-uid-123")

    assert str(account) == "dummy"


# The settings helper a provider issue calls (#177).


def _register(**values: object) -> tuple[dict[str, object], list[str]]:
    providers: dict[str, object] = {}
    apps: list[str] = []
    arguments: dict[str, object] = {
        "provider_id": "example",
        "app_path": "allauth.socialaccount.providers.example",
        "enabled": False,
        "enabled_var": "EXAMPLE_LOGIN_ENABLED",
        "client_id": "",
        "client_id_var": "EXAMPLE_CLIENT_ID",
        "secret": "",
        "secret_var": "EXAMPLE_SECRET",
        **values,
    }
    _social_provider(providers, apps, **arguments)  # type: ignore[arg-type]
    return providers, apps


def test_a_provider_is_off_when_its_flag_is_off() -> None:
    assert _register() == ({}, [])
    assert _register(client_id="made-up-id", secret="made-up-secret") == ({}, [])


def test_a_provider_is_on_with_its_flag_and_both_credentials() -> None:
    providers, apps = _register(
        enabled=True, client_id="made-up-id", secret="made-up-secret"
    )

    assert apps == ["allauth.socialaccount.providers.example"]
    assert providers == {
        "example": {
            "APPS": [{"client_id": "made-up-id", "secret": "made-up-secret", "key": ""}]
        }
    }


@pytest.mark.parametrize(
    ("enabled", "client_id", "secret", "named"),
    [
        (False, "made-up-id", "", "EXAMPLE_SECRET"),
        (False, "", "made-up-secret", "EXAMPLE_CLIENT_ID"),
        (True, "", "", "EXAMPLE_CLIENT_ID"),
        (True, "made-up-id", "", "EXAMPLE_SECRET"),
    ],
)
def test_a_half_set_provider_stops_startup_without_echoing_a_value(
    enabled: bool, client_id: str, secret: str, named: str
) -> None:
    with pytest.raises(ImproperlyConfigured) as raised:
        _register(enabled=enabled, client_id=client_id, secret=secret)

    message = str(raised.value)
    assert named in message
    assert "made-up" not in message


# URLs.


def test_provider_callbacks_live_under_allauth_accounts() -> None:
    assert reverse("dummy_authenticate") == "/_allauth/accounts/dummy/authenticate/"


def test_allauths_provider_login_pages_are_not_served() -> None:
    with pytest.raises(NoReverseMatch):
        reverse("dummy_login")
    assert Client().get("/_allauth/accounts/dummy/login/").status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_the_provider_token_endpoint_is_not_served(base: str) -> None:
    client = browser_client() if base == BROWSER else Client()
    headers = csrf_header(client) if base == BROWSER else {}
    body = {
        "provider": "dummy",
        "process": "login",
        "token": {"id_token": json.dumps({"id": 1, "email": "x@example.org"})},
    }

    response = client.post(
        f"{base}/auth/provider/token",
        body,
        content_type="application/json",
        headers=headers,
    )

    assert response.status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("method", "endpoint"),
    [
        ("post", "auth/provider/redirect"),
        ("get", "auth/provider/signup"),
        ("post", "auth/provider/signup"),
        ("post", "auth/provider/token"),
        ("get", "account/providers"),
        ("delete", "account/providers"),
    ],
)
def test_the_app_client_serves_no_social_login(method: str, endpoint: str) -> None:
    response = getattr(Client(), method)(
        f"{APP}/{endpoint}", {}, content_type="application/json"
    )

    assert response.status_code == 404


@pytest.mark.django_db
def test_the_browser_config_lists_the_configured_providers() -> None:
    data = Client().get(f"{BROWSER}/config").json()["data"]

    providers = data["socialaccount"]["providers"]
    assert [provider["id"] for provider in providers] == ["dummy"]


def test_allauths_social_admins_are_unregistered() -> None:
    from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
    from django.contrib import admin

    for model in (SocialAccount, SocialApp, SocialToken):
        assert not admin.site.is_registered(model), model


def test_the_account_api_document_has_no_provider_token_path() -> None:
    from apps.accounts.openapi import open_schema

    paths = open_schema()["paths"]

    assert not [path for path in paths if path.endswith("/auth/provider/token")]
    for endpoint in ("auth/provider/signup", "account/providers"):
        for operation in paths[f"/_allauth/{{client}}/v1/{endpoint}"].values():
            assert "browser client only" in operation["description"]
