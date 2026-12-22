"""OPEN's social account adapter and redirect rules (#176, ADR 0151)."""

from typing import Any

import pytest
from allauth.account.utils import user_email
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.providers.oauth2 import views as oauth2_views
from allauth.socialaccount.providers.oauth2.views import OAuth2Adapter
from allauth.socialaccount.providers.openid_connect.views import (
    OpenIDConnectOAuth2Adapter,
)
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from pytest_django.fixtures import Settings

from apps.accounts.adapter import AccountAdapter
from apps.accounts.tests.headless import BROWSER, HeadlessSession
from apps.accounts.tests.social import (
    CALLBACK_URL,
    error_of,
    pending_flow,
    provider_login,
    redirect_to_provider,
)

FRONTEND_URL: str = settings.FRONTEND_URL
EMAIL = "provider.player@example.org"


@pytest.mark.parametrize(
    "url",
    [
        "/account/provider/callback",
        "/account/provider/callback?next=%2Fhome",
        f"{FRONTEND_URL}/account/provider/callback",
        FRONTEND_URL,
    ],
)
def test_a_relative_path_or_the_web_apps_origin_is_safe(url: str) -> None:
    assert AccountAdapter().is_safe_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "",
        "//evil.example.org/x",
        "/\\evil.example.org/x",
        "https://evil.example.org/account/provider/callback",
        f"{FRONTEND_URL}.evil.example.org/x",
        f"{FRONTEND_URL}:9999/x",
        FRONTEND_URL.replace("://", "://user@"),
        "javascript:alert(1)",
        "account/provider/callback",
        "/account/\nprovider",
        "/account/ provider",
        None,
    ],
)
def test_any_other_url_is_unsafe(url: str | None) -> None:
    assert AccountAdapter().is_safe_url(url) is False


@pytest.mark.django_db
def test_an_unsafe_callback_url_is_refused_before_any_provider_redirect() -> None:
    session = HeadlessSession(BROWSER)

    response = redirect_to_provider(session, callback_url="https://evil.example.org/")

    assert response.status_code == 302
    location = response["Location"]
    assert location.startswith(
        settings.HEADLESS_FRONTEND_URLS["socialaccount_login_error"]
    )
    assert "evil" not in location
    assert "socialaccount_states" not in session.client.session


@pytest.mark.django_db
def test_an_unknown_process_is_refused() -> None:
    session = HeadlessSession(BROWSER)

    response = redirect_to_provider(session, process="redirect")

    assert response.status_code == 302
    assert response["Location"].startswith(
        settings.HEADLESS_FRONTEND_URLS["socialaccount_login_error"]
    )
    assert "socialaccount_states" not in session.client.session


@pytest.mark.django_db
def test_a_provider_login_never_signs_up_by_itself() -> None:
    session = HeadlessSession(BROWSER)

    response = provider_login(session, email=EMAIL, verified=True)

    assert response.status_code == 302
    assert response["Location"] == CALLBACK_URL
    assert error_of(response) is None
    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "provider_signup"
    assert not get_user_model().objects.exists()
    assert not SocialAccount.objects.exists()


@pytest.mark.django_db
def test_the_pending_signup_keeps_no_provider_profile() -> None:
    session = HeadlessSession(BROWSER)
    provider_login(session, email=EMAIL, verified=True)

    pending = session.client.session["socialaccount_sociallogin"]

    assert pending["account"]["extra_data"] == {}
    assert "Provideria" not in str(pending["user"])


def test_populate_user_copies_only_the_email() -> None:
    from allauth.socialaccount.models import SocialLogin

    from apps.accounts.social_adapter import SocialAccountAdapter

    login = SocialLogin(user=get_user_model()())
    user = SocialAccountAdapter().populate_user(
        RequestFactory().get("/"),
        login,
        {
            "email": EMAIL,
            "first_name": "Provideria",
            "last_name": "Profilename",
            "name": "Provideria Profilename",
            "username": "provideria",
        },
    )

    assert user_email(user) == EMAIL
    assert not hasattr(user, "first_name") or not user.first_name
    assert "Provideria" not in str(vars(user))


@pytest.mark.parametrize("adapter_class", [OAuth2Adapter, OpenIDConnectOAuth2Adapter])
def test_the_callback_url_sent_to_a_provider_is_on_the_web_apps_origin(
    adapter_class: Any,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    # The API's own host, which the request names: never the callback's.
    settings.ALLOWED_HOSTS = ["api.example.org"]
    path = "/_allauth/accounts/example/login/callback/"
    monkeypatch.setattr(oauth2_views, "reverse", lambda *a, **k: path)
    from allauth.socialaccount.providers.openid_connect import views as oidc_views

    monkeypatch.setattr(oidc_views, "reverse", lambda *a, **k: path)
    request = RequestFactory().get("/", HTTP_HOST="api.example.org")
    adapter = adapter_class.__new__(adapter_class)
    adapter.provider_id = "example"
    adapter.redirect_uri_protocol = None

    assert adapter.get_callback_url(request, None) == f"{FRONTEND_URL}{path}"


def test_the_connect_fallback_redirect_is_on_the_web_app() -> None:
    from apps.accounts.social_adapter import SocialAccountAdapter

    assert (
        SocialAccountAdapter().get_connect_redirect_url(RequestFactory().get("/"), None)
        == settings.HEADLESS_FRONTEND_URLS["socialaccount_login_error"]
    )
