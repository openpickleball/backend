"""The new token line of ``sandbox_check`` passes when the new token was
fetched but not used yet, also after the daily cleanup (#88).

The activity record knows when the first token expired. The check ignored
that time and looked for an expired token among the stored ones, which
``clear_expired_tokens`` had deleted.
"""

import base64
from collections.abc import Callable, Iterator
from datetime import timedelta
from io import StringIO

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.accounts.tests.factories import UserFactory
from apps.partners.tasks import clear_expired_tokens
from apps.sandbox import activity, seed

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


def _fetch() -> str:
    pair = f"{seed.SANDBOX_CLIENT_ID}:{seed.SANDBOX_CLIENT_SECRET}".encode()
    response = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "matches:read"},
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )
    assert response.status_code == 200, response.content
    token: str = response.json()["access_token"]
    return token


def _use(token: str) -> None:
    response = Client().get(LIST_URL, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200


def _passes() -> bool:
    before = activity.read(seed.SANDBOX_CLIENT_ID)
    out = StringIO()
    call_command("sandbox_check", "--client-id", seed.SANDBOX_CLIENT_ID, stdout=out)
    # The command only reads the record.
    assert activity.read(seed.SANDBOX_CLIENT_ID) == before
    [line] = [line for line in out.getvalue().splitlines() if "new token" in line]
    return line.startswith("[pass]")


def test_an_unused_new_token_keeps_the_pass_after_the_cleanup(
    sandbox: None, later: Later
) -> None:
    _use(_fetch())
    later(timedelta(minutes=61))
    _fetch()
    assert _passes()

    clear_expired_tokens()

    assert AccessToken.objects.count() == 1
    assert _passes()


def test_an_unused_token_that_overlaps_is_not_a_pass(
    sandbox: None, later: Later
) -> None:
    _use(_fetch())
    later(timedelta(minutes=30))
    _fetch()
    assert not _passes()

    later(timedelta(minutes=61))
    clear_expired_tokens()

    assert AccessToken.objects.count() == 1
    assert not _passes()


def test_a_first_expiry_still_to_come_is_not_a_pass(sandbox: None) -> None:
    """Even with a stored token dated after it."""
    _use(_fetch())
    _fetch()
    newest = AccessToken.objects.latest("pk")
    AccessToken.objects.filter(pk=newest.pk).update(
        created=timezone.now() + timedelta(hours=2)
    )

    assert not _passes()


def test_a_players_stored_token_is_not_the_new_one(sandbox: None, later: Later) -> None:
    _use(_fetch())
    later(timedelta(minutes=61))
    _fetch()
    AccessToken.objects.filter(pk=AccessToken.objects.latest("pk").pk).update(
        user=UserFactory.create()
    )

    clear_expired_tokens()

    assert AccessToken.objects.count() == 1
    assert not _passes()
