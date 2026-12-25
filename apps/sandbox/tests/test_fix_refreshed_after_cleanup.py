"""The new token line of ``sandbox_check`` keeps its pass after the daily
cleanup (#88).

The sandbox runs beat, whose daily ``clear_expired_tokens`` deletes expired
client credentials tokens. The line read only the stored tokens, so it went
back to not yet once the expired one was gone.
"""

import base64
from collections.abc import Callable, Iterator
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory, override_settings
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tasks import clear_expired_tokens
from apps.sandbox import activity, seed
from apps.sandbox.middleware import SandboxActivityMiddleware

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

AccessToken = get_access_token_model()
MIDDLEWARE = "apps.sandbox.middleware.SandboxActivityMiddleware"
LIST_URL = "/api/v1/partner/matches"

type Later = Callable[[timedelta], None]


@pytest.fixture
def sandbox() -> Iterator[None]:
    cache.clear()
    with override_settings(
        OPEN_SANDBOX=True, DEBUG=True, MIDDLEWARE=[*settings.MIDDLEWARE, MIDDLEWARE]
    ):
        call_command("sandbox_setup", stdout=StringIO())
        yield
    cache.clear()


@pytest.fixture
def later(monkeypatch: pytest.MonkeyPatch) -> Later:
    """Move Django's clock on from where the test began."""
    start = timezone.now()

    def move(by: timedelta) -> None:
        monkeypatch.setattr(timezone, "now", lambda: start + by)

    return move


def _use_new_token() -> str:
    pair = f"{seed.SANDBOX_CLIENT_ID}:{seed.SANDBOX_CLIENT_SECRET}".encode()
    response = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "matches:read"},
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )
    assert response.status_code == 200, response.content
    token: str = response.json()["access_token"]
    assert _use(token).status_code == 200
    return token


def _use(token: str) -> Any:
    return Client().get(LIST_URL, headers={"Authorization": f"Bearer {token}"})


def _passes() -> bool:
    out = StringIO()
    call_command("sandbox_check", "--client-id", seed.SANDBOX_CLIENT_ID, stdout=out)
    [line] = [line for line in out.getvalue().splitlines() if "new token" in line]
    return line.startswith("[pass]")


def test_the_pass_stays_after_the_expired_token_is_deleted(
    sandbox: None, later: Later
) -> None:
    _use_new_token()
    later(timedelta(minutes=61))
    _use_new_token()
    assert _passes()

    clear_expired_tokens()

    assert AccessToken.objects.count() == 1
    assert _passes()


def test_the_pass_stays_after_every_token_is_deleted(
    sandbox: None, later: Later
) -> None:
    _use_new_token()
    later(timedelta(minutes=61))
    _use_new_token()
    later(timedelta(days=1))

    clear_expired_tokens()

    assert not AccessToken.objects.exists()
    assert _passes()


def test_a_new_token_after_the_cleanup_passes(sandbox: None, later: Later) -> None:
    """The cleanup ran before the new token was asked for."""
    _use_new_token()
    later(timedelta(days=1))
    clear_expired_tokens()
    assert not _passes()

    _use_new_token()

    assert _passes()


def test_a_token_that_overlaps_the_first_is_not_a_pass(
    sandbox: None, later: Later
) -> None:
    _use_new_token()
    later(timedelta(minutes=30))
    overlapping = _use_new_token()
    later(timedelta(minutes=61))
    assert _use(overlapping).status_code == 200
    assert not _passes()

    clear_expired_tokens()

    assert not _passes()


def test_a_players_token_does_not_count(sandbox: None) -> None:
    """Neither as the one that expired nor as the new one."""
    application = PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)
    player = UserFactory.create()
    now = timezone.now()
    hour = timedelta(hours=1)
    middleware = SandboxActivityMiddleware(lambda request: HttpResponse())

    def use(user: Any, created: Any) -> None:
        request: HttpRequest = RequestFactory().get(LIST_URL)
        request.auth = AccessToken(  # type: ignore[attr-defined]
            application=application, user=user, created=created, expires=created + hour
        )
        middleware(request)

    use(player, now - 5 * hour)
    use(None, now - 3 * hour)
    assert not _passes()

    use(player, now)
    assert not _passes()


def test_a_record_from_before_still_loads(sandbox: None) -> None:
    cache.set(
        activity.cache_key(seed.SANDBOX_CLIENT_ID),
        {"duplicates": 2, "throttled": 1, "early": 0, "waited": 1, "retry_at": None},
    )

    assert not _passes()
    _use_new_token()

    record = activity.read(seed.SANDBOX_CLIENT_ID)
    assert (record.duplicates, record.throttled, record.waited) == (2, 1, 1)
