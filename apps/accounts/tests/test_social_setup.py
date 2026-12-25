"""Social login's shared setup (#176, ADR 0151): settings, URLs, and what
is never served.

Every provider is off by default. These tests read the production settings
module itself (``config.settings``), or start it in a subprocess with a
fixed environment, and use allauth's ``dummy`` provider, which only the
test settings install. Google (#177) and Facebook (#178) are the real
providers. Made-up credentials only.
"""

import json
from pathlib import Path

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import Client
from django.urls import NoReverseMatch, reverse

import config.settings as production
from apps.accounts.tests.headless import APP, BROWSER, browser_client, csrf_header
from config.settings import _social_provider
from config.test_runner import _with_test_providers
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

DUMMY_APP = "allauth.socialaccount.providers.dummy"
GOOGLE_APP = "allauth.socialaccount.providers.google"
GOOGLE_VARS = ("GOOGLE_LOGIN_ENABLED", "GOOGLE_CLIENT_ID", "GOOGLE_SECRET")
MADE_UP_GOOGLE = {
    "GOOGLE_CLIENT_ID": "made-up-client-id",
    "GOOGLE_SECRET": "made-up-secret",
}
GOOGLE_ON = {**MADE_UP_GOOGLE, "GOOGLE_LOGIN_ENABLED": "true"}
GOOGLE_CONFIGURED = {
    "google": {
        "SCOPE": ["openid", "email"],
        "AUTH_PARAMS": {"access_type": "online"},
        "OAUTH_PKCE_ENABLED": True,
        "APPS": [
            {"client_id": "made-up-client-id", "secret": "made-up-secret", "key": ""}
        ],
    }
}
FACEBOOK_APP = "allauth.socialaccount.providers.facebook"
FACEBOOK_VARS = ("FACEBOOK_LOGIN_ENABLED", "FACEBOOK_CLIENT_ID", "FACEBOOK_SECRET")
MADE_UP_FACEBOOK = {
    "FACEBOOK_CLIENT_ID": "made-up-app-id",
    "FACEBOOK_SECRET": "made-up-app-secret",
}
FACEBOOK_ON = {**MADE_UP_FACEBOOK, "FACEBOOK_LOGIN_ENABLED": "true"}
FACEBOOK_CONFIGURED = {
    "facebook": {
        "METHOD": "oauth2",
        "VERSION": "v26.0",
        "SCOPE": ["email", "public_profile"],
        "FIELDS": ["id", "email"],
        "OAUTH_PKCE_ENABLED": False,
        "APPS": [
            {"client_id": "made-up-app-id", "secret": "made-up-app-secret", "key": ""}
        ],
    }
}


def test_socialaccount_is_installed_after_the_account_app() -> None:
    apps = production.INSTALLED_APPS

    assert apps.index("allauth.socialaccount") == (apps.index("allauth.account") + 1)


def test_the_production_spec_does_not_turn_google_on() -> None:
    spec = Path(settings.BASE_DIR, ".do", "production.yaml").read_text()

    assert not [name for name in GOOGLE_VARS if name in spec]


PRINT_PROVIDERS = """
import json
import django
from django.conf import settings
django.setup()
from allauth.socialaccount.providers import registry
apps = settings.INSTALLED_APPS
print(json.dumps({
    "apps": [a for a in apps if "providers" in a],
    "after": apps[apps.index("allauth.socialaccount") + 1],
    "providers": [c.id for c in registry.get_class_list()],
    "configured": settings.SOCIALACCOUNT_PROVIDERS,
}))
"""


in_both_modes = pytest.mark.parametrize(
    "base", [LOCAL_DEBUG, PRODUCTION_LIKE], ids=["debug", "live"]
)


@in_both_modes
@pytest.mark.parametrize(
    "credentials",
    [{}, MADE_UP_GOOGLE, MADE_UP_FACEBOOK, {**MADE_UP_GOOGLE, **MADE_UP_FACEBOOK}],
    ids=["empty", "google-flag-off", "facebook-flag-off", "both-flags-off"],
)
def test_settings_start_with_no_provider(
    base: dict[str, str], credentials: dict[str, str]
) -> None:
    result = _run(["-c", PRINT_PROVIDERS], {**base, **credentials})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "apps": [],
        "after": "allauth.mfa",
        "providers": [],
        "configured": {},
    }


@in_both_modes
@pytest.mark.parametrize(
    ("turned_on", "apps", "configured"),
    [
        (GOOGLE_ON, [GOOGLE_APP], GOOGLE_CONFIGURED),
        (FACEBOOK_ON, [FACEBOOK_APP], FACEBOOK_CONFIGURED),
        (
            {**GOOGLE_ON, **FACEBOOK_ON},
            [GOOGLE_APP, FACEBOOK_APP],
            {**GOOGLE_CONFIGURED, **FACEBOOK_CONFIGURED},
        ),
    ],
    ids=["google", "facebook", "both"],
)
def test_a_provider_is_on_with_its_own_flag_and_both_credentials(
    base: dict[str, str],
    turned_on: dict[str, str],
    apps: list[str],
    configured: dict[str, object],
) -> None:
    result = _run(["-c", PRINT_PROVIDERS], {**base, **turned_on})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "apps": apps,
        "after": apps[0],
        "providers": list(configured),
        "configured": configured,
    }


@pytest.mark.parametrize(
    ("turned_on", "missing"),
    [
        *[(GOOGLE_ON, name) for name in GOOGLE_VARS[1:]],
        *[(FACEBOOK_ON, name) for name in FACEBOOK_VARS[1:]],
    ],
)
def test_a_half_set_provider_stops_the_app_without_echoing_a_value(
    turned_on: dict[str, str], missing: str
) -> None:
    result = _run(["manage.py", "check"], {**PRODUCTION_LIKE, **turned_on, missing: ""})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert missing in result.stderr
    assert "made-up" not in result.stderr


@pytest.mark.parametrize("names", [GOOGLE_VARS, FACEBOOK_VARS], ids=lambda n: n[0])
def test_a_provider_turned_on_without_credentials_stops_startup(
    names: tuple[str, ...],
) -> None:
    result = _run(["manage.py", "check"], {**PRODUCTION_LIKE, names[0]: "true"})

    assert result.returncode != 0
    for name in names:
        assert name in result.stderr


def test_the_tests_install_the_dummy_google_and_facebook_providers() -> None:
    assert DUMMY_APP in settings.INSTALLED_APPS
    assert GOOGLE_APP in settings.INSTALLED_APPS
    assert FACEBOOK_APP in settings.INSTALLED_APPS
    assert DUMMY_APP not in production.INSTALLED_APPS
    # Google and Facebook have no credentials here, so neither is listed.
    assert settings.SOCIALACCOUNT_PROVIDERS == {"dummy": {}}


@pytest.mark.parametrize(
    "already",
    [[], [GOOGLE_APP], [FACEBOOK_APP], [GOOGLE_APP, FACEBOOK_APP]],
    ids=["off", "google", "facebook", "both"],
)
def test_the_tests_install_each_provider_once(already: list[str]) -> None:
    apps = ["allauth.socialaccount", *already, "allauth.mfa"]

    assert _with_test_providers(apps) == [
        "allauth.socialaccount",
        DUMMY_APP,
        GOOGLE_APP,
        FACEBOOK_APP,
        "allauth.mfa",
    ]


def test_a_developers_env_never_configures_a_provider_in_the_tests() -> None:
    script = (
        "import os; os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_test'\n"
        "import json; from django.conf import settings\n"
        "print(json.dumps([settings.SOCIALACCOUNT_PROVIDERS,"
        f" settings.INSTALLED_APPS.count({GOOGLE_APP!r}),"
        f" settings.INSTALLED_APPS.count({FACEBOOK_APP!r})]))"
    )

    result = _run(["-c", script], {**LOCAL_DEBUG, **GOOGLE_ON, **FACEBOOK_ON})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [{"dummy": {}}, 1, 1]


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
    configured = [
        *settings.SOCIALACCOUNT_PROVIDERS.values(),
        production.GOOGLE_PROVIDER_OPTIONS,
        production.FACEBOOK_PROVIDER_OPTIONS,
    ]
    for config in configured:
        assert "VERIFIED_EMAIL" not in config
        assert "EMAIL_AUTHENTICATION" not in config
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


def test_a_providers_options_are_set_next_to_its_credentials() -> None:
    options = {"SCOPE": ["made-up"], "AUTH_PARAMS": {"made": "up"}}

    providers, _ = _register(
        enabled=True, client_id="made-up-id", secret="made-up-secret", options=options
    )

    assert providers == {
        "example": {
            "SCOPE": ["made-up"],
            "AUTH_PARAMS": {"made": "up"},
            "APPS": [
                {"client_id": "made-up-id", "secret": "made-up-secret", "key": ""}
            ],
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
