"""Closing an Organizer never resets what its admin may ask for (#889 review).

New verification requests and evidence check runs are limited per
Organizer. A close frees a place under ``ORGANIZER_CREATE_LIMIT_PER_ACCOUNT``,
so an Account that creates, asks, and closes in a loop would get a new
budget each time. Each limit is counted per Account too: the per-Organizer
limit times the number of Organizers an Account may create. Made-up data
only.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.models import (
    Organizer,
    OrganizerVerificationQuestion,
    OrganizerVerificationRequest,
)
from apps.clubs.tests.factories import request_form_body
from apps.players.tests.factories import PlayerFactory
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

BASE = "/api/v1/organizer/organizers"
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}
NOW = 1_800_000_000.0
HOUR = 60 * 60
DAY = 24 * HOUR


@pytest.fixture(autouse=True)
def _limits(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[None]:
    """Two Organizers per Account, and a stopped throttle clock."""
    settings.ORGANIZER_CREATE_LIMIT_PER_ACCOUNT = 2
    cache.clear()
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: NOW))
    yield
    cache.clear()


@pytest.fixture
def client() -> Client:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    client = Client()
    client.force_login(account)
    return client


def _send(client: Client, method: str, path: str, body: object = None) -> Any:
    return getattr(client, method)(
        path, data=json.dumps(body), content_type="application/json"
    )


def _create(client: Client) -> str:
    """A new Organizer's path."""
    created = _send(client, "post", BASE, {"name": "Made-up Ladder"})
    assert created.status_code == 201, created.content
    return f"{BASE}/{created.json()['organizer']}"


def _request(client: Client, path: str) -> Any:
    return _send(client, "post", f"{path}/verification-request", request_form_body())


def _withdraw_and_close(client: Client, path: str) -> None:
    assert client.delete(f"{path}/verification-request").status_code == 204
    assert client.post(f"{path}/close").status_code == 204


def test_a_new_organizer_after_a_close_gives_no_new_requests(
    client: Client, settings: Any
) -> None:
    settings.API_ORGANIZER_VERIFICATION_REQUEST_THROTTLE_PER_DAY = 1
    for _ in range(2):
        path = _create(client)
        assert _request(client, path).status_code == 201
        _withdraw_and_close(client, path)
    path = _create(client)

    refused = _request(client, path)

    assert refused.status_code == 429
    assert refused.json() == THROTTLED
    assert refused["Retry-After"] == str(int(DAY - NOW % DAY))
    assert OrganizerVerificationRequest.objects.count() == 2


@pytest.mark.parametrize("last", ["checks", "update"])
def test_a_new_organizer_after_a_close_gives_no_new_check_runs(
    client: Client, settings: Any, last: str
) -> None:
    settings.API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR = 1
    for _ in range(2):
        path = _create(client)
        assert _request(client, path).status_code == 201
        checks = client.post(f"{path}/verification-request/checks")
        assert checks.status_code == 202
        _withdraw_and_close(client, path)
    path = _create(client)
    assert _request(client, path).status_code == 201

    if last == "checks":
        refused = client.post(f"{path}/verification-request/checks")
    else:
        organizer = Organizer.objects.get(closed_at__isnull=True)
        OrganizerVerificationQuestion.objects.create(
            request=organizer.verification_requests.get(), note="Made-up question."
        )
        refused = _send(
            client, "patch", f"{path}/verification-request", request_form_body()
        )

    assert refused.status_code == 429
    assert refused.json() == THROTTLED
    assert refused["Retry-After"] == str(int(HOUR - NOW % HOUR))
