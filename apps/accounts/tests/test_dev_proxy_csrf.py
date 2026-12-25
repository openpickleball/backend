"""The web app's dev server proxy is same-origin for CSRF (#196).

The SvelteKit dev server at http://localhost:5173 proxies /api and
/_allauth to runserver with ``changeOrigin: false``, so Django gets the
browser's own ``Host`` and ``Origin``. Django's CSRF check compares the
``Origin`` with the request's host, so the cookie-based browser client
signs in with ``CSRF_TRUSTED_ORIGINS`` empty. Made-up data only.
"""

import pytest
from allauth.account.models import EmailAddress
from django.conf import settings
from django.test import Client
from pytest_django.fixtures import Settings

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import BROWSER, PASSWORD, login

DEV_HOST = "localhost:5173"
DEV_ORIGIN = f"http://{DEV_HOST}"
EMAIL = "proxy.player@example.org"


@pytest.fixture
def proxied(settings: Settings) -> Client:
    """A CSRF-enforcing browser client whose requests carry the dev
    server's Host, with the local defaults for hosts and trusted origins."""
    settings.ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
    settings.CSRF_TRUSTED_ORIGINS = []
    account = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    client = Client(enforce_csrf_checks=True, HTTP_HOST=DEV_HOST)
    assert client.get(f"{BROWSER}/config").status_code == 200
    return client


def _token(client: Client) -> str:
    return str(client.cookies[settings.CSRF_COOKIE_NAME].value)


@pytest.mark.django_db
def test_same_origin_login_through_the_proxy_passes_csrf(proxied: Client) -> None:
    response = login(
        proxied,
        BROWSER,
        EMAIL,
        Origin=DEV_ORIGIN,
        **{"X-CSRFToken": _token(proxied)},
    )

    assert response.status_code == 200, response.content


@pytest.mark.django_db
def test_another_origin_is_still_refused(proxied: Client) -> None:
    # The check is on: an Origin that is not the request's host fails it.
    response = login(
        proxied,
        BROWSER,
        EMAIL,
        Origin="http://localhost:8000",
        **{"X-CSRFToken": _token(proxied)},
    )

    assert response.status_code == 403
