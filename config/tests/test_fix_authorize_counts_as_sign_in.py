"""The page that a player opens in Log in with OPEN counted as a partner's API
call, and its error pages as refused partner requests (#808, OD5, OD32).
Made-up data only."""

import pytest
from django.http import HttpResponse
from django.test import Client, RequestFactory

from config import request_counters
from config.request_counters import RequestCountersMiddleware
from config.tests.counter_store import CounterStore


def _counted(store: CounterStore) -> set[str]:
    request_counters.flush()
    return {name for fields in store.hashes.values() for name in fields}


@pytest.mark.django_db
def test_od32_the_authorize_page_is_in_the_sign_in_area(
    client: Client, counter_store: CounterStore
) -> None:
    response = client.get("/oauth/authorize/", {"client_id": "made-up"})

    assert response.status_code == 400
    found = _counted(counter_store)
    assert "result:sign_in:4xx" in found
    assert not [name for name in found if "partner" in name]


@pytest.mark.parametrize("path", ["/oauth/token/", "/oauth/revoke_token/"])
def test_the_calls_of_a_partners_server_stay_in_the_partner_area(
    rf: RequestFactory, counter_store: CounterStore, path: str
) -> None:
    RequestCountersMiddleware(lambda _: HttpResponse())(rf.post(path))

    assert "result:partner:2xx" in _counted(counter_store)
