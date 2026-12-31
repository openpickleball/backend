"""A sandbox answers 503, not 500, when its Valkey is down (#933).

The activity middleware writes to the cache after the view, so it must not
break the answer of a request that the cache already failed. Made-up data only.
"""

import secrets
from datetime import timedelta
from typing import Any

import pytest
import redis
from django.conf import settings as django_settings
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.partners.tests.factories import linking_application
from config.tests.broken_cache import FAULTS, Fault, broken_cache

pytestmark = pytest.mark.django_db

MIDDLEWARE = "apps.sandbox.middleware.SandboxActivityMiddleware"
MATCHES = "/api/v1/partner/matches"


@pytest.fixture
def headers(settings: Any) -> dict[str, str]:
    settings.MIDDLEWARE = [*django_settings.MIDDLEWARE, MIDDLEWARE]
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=linking_application(),
        scope="matches:read",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return {"Authorization": f"Bearer {raw}"}


@pytest.mark.parametrize("fault", FAULTS)
def test_a_partner_request_answers_503(
    fault: Fault,
    headers: dict[str, str],
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Client(raise_request_exception=False)
    assert client.get(MATCHES, headers=headers).status_code == 200

    with broken_cache(fault, settings, monkeypatch):
        response = client.get(MATCHES, headers=headers)

    assert response.status_code == 503, response.content
    assert response.json()["code"] == "unavailable"
    assert response["Retry-After"] == "30"


def _fail_to_store(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise error

    monkeypatch.setattr("apps.sandbox.activity.write", fail)


def test_an_answer_whose_activity_is_not_stored_is_kept(
    headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _fail_to_store(
        monkeypatch, redis.exceptions.TimeoutError("Timeout at made-up-host.invalid")
    )

    response = Client(raise_request_exception=False).get(MATCHES, headers=headers)

    assert response.status_code == 200
    (record,) = [r for r in caplog.records if r.name == "apps.sandbox.middleware"]
    assert "TimeoutError" in record.getMessage()
    assert "made-up-host" not in caplog.text


def test_another_error_while_storing_is_still_a_500(
    headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_to_store(monkeypatch, redis.exceptions.ResponseError("OOM"))

    response = Client(raise_request_exception=False).get(MATCHES, headers=headers)

    assert response.status_code == 500
