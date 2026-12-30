"""A wrong client secret counts at the revoke endpoint too (#816).

It was counted at the token endpoint only, so somebody could try secrets at
the other one unseen. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.partners.tests.factories import approved_application
from config import security_counts
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

REVOKE = "/oauth/revoke_token/"
SECRET = "made-up-client-secret-for-tests-only"


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    cache.clear()
    security_counts.forget()
    yield
    cache.clear()
    security_counts.forget()


def _sent(**changes: str) -> dict[str, str]:
    application = approved_application(client_secret=SECRET)
    return {
        "client_id": application.client_id,
        "client_secret": SECRET,
        "token": "made-up-token",
        **changes,
    }


def test_a_wrong_secret_counts(client: Client, counter_store: CounterStore) -> None:
    response = client.post(REVOKE, _sent(client_secret="wrong"))

    assert response.status_code == 401
    assert counter_store.refusals() == {"partner_tokens:invalid_client": 1}


def test_a_request_without_a_token_counts(
    client: Client, counter_store: CounterStore
) -> None:
    response = client.post(REVOKE, _sent(token=""))

    assert response.status_code == 400
    assert counter_store.refusals() == {"partner_tokens:invalid_request": 1}


def test_an_unknown_token_counts_nothing(
    client: Client, counter_store: CounterStore
) -> None:
    response = client.post(REVOKE, _sent())

    assert (response.status_code, response.content) == (200, b"")
    assert counter_store.refusals() == {}


def test_a_wrong_method_counts_nothing(
    client: Client, counter_store: CounterStore
) -> None:
    assert client.get(REVOKE).status_code == 405

    assert counter_store.refusals() == {}


def test_a_request_over_the_limit_is_a_limit(
    client: Client, counter_store: CounterStore, settings: Any
) -> None:
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 0

    assert client.post(REVOKE, {}).status_code == 429

    assert counter_store.refusals() == {"rate_limited:oauth": 1}
