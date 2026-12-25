"""The 429 line of ``sandbox_check`` judges the latest 429 only (#74).

One early request (say, requests in flight when a 429 came) must not fail
the line forever: a later 429 that the application waited out passes it.
A 429 whose wait no request has ended yet says so, rather than reporting
"0 requests came before Retry-After".
"""

import base64
from collections.abc import Iterator
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone

from apps.sandbox import activity, seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

MIDDLEWARE = "apps.sandbox.middleware.SandboxActivityMiddleware"
LIST_URL = "/api/v1/partner/matches"


@pytest.fixture
def sandbox() -> Iterator[None]:
    cache.clear()
    with override_settings(
        OPEN_SANDBOX=True, DEBUG=True, MIDDLEWARE=[*settings.MIDDLEWARE, MIDDLEWARE]
    ):
        call_command("sandbox_setup", stdout=StringIO())
        yield
    cache.clear()


def _token() -> str:
    pair = f"{seed.SANDBOX_CLIENT_ID}:{seed.SANDBOX_CLIENT_SECRET}".encode()
    response = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "matches:read"},
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )
    assert response.status_code == 200, response.content
    token: str = response.json()["access_token"]
    return token


def _get(token: str) -> Any:
    return Client().get(LIST_URL, headers={"Authorization": f"Bearer {token}"})


def _wait_passes() -> None:
    """As if the pending Retry-After had passed."""
    activity.write(
        seed.SANDBOX_CLIENT_ID,
        activity.read(seed.SANDBOX_CLIENT_ID).with_retry_at(
            timezone.now() - timedelta(seconds=1)
        ),
    )


def _throttle_line() -> str:
    out = StringIO()
    call_command("sandbox_check", "--client-id", seed.SANDBOX_CLIENT_ID, stdout=out)
    return next(line for line in out.getvalue().splitlines() if "429" in line)


def test_a_later_waited_429_passes_after_an_early_request(sandbox: None) -> None:
    token = _token()
    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=1):
        assert _get(token).status_code == 200
        assert _get(token).status_code == 429
        # Early: before Retry-After allowed it.
        assert _get(token).status_code == 429
    _wait_passes()
    assert _get(token).status_code == 200
    # A later 429, waited out.
    with override_settings(API_PARTNER_THROTTLE_PER_DAY=1):
        assert _get(token).status_code == 429
    _wait_passes()
    assert _get(token).status_code == 200

    assert _throttle_line().startswith("[pass]")


def test_a_wait_no_request_has_ended_says_so(sandbox: None) -> None:
    token = _token()
    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=1):
        assert _get(token).status_code == 200
        assert _get(token).status_code == 429

    line = _throttle_line()

    assert line.startswith("[not yet]")
    assert "no request after the wait yet" in line
    assert "0 requests" not in line
