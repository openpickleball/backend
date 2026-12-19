"""The network stats answer only ``If-None-Match`` (#580, ADR 0143).

``If-Match`` and ``If-Unmodified-Since`` got Django's empty 412, which the
operation does not declare. Each now gets the 200 and its body. Made-up
data only.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.network.models import NetworkSnapshot

pytestmark = pytest.mark.django_db

URL = "/api/v1/status/network"


@pytest.fixture(autouse=True)
def _stored_snapshot() -> Iterator[None]:
    cache.clear()
    NetworkSnapshot.objects.create(
        pk=1,
        generated_at=datetime(2026, 6, 30, 12, 10, tzinfo=UTC),
        matches_total=1230,
    )
    yield
    cache.clear()


def _get(headers: dict[str, str]) -> Any:
    return Client().get(URL, headers=headers)


@pytest.mark.parametrize(
    "headers",
    [
        {"if-match": '"another"'},
        {"if-unmodified-since": "Tue, 30 Jun 2026 12:00:00 GMT"},
        {"if-unmodified-since": "Tue, 30 Jun 2099 12:00:00 GMT"},
    ],
)
def test_other_conditional_headers_get_the_200_and_its_body(
    headers: dict[str, str],
) -> None:
    response = _get(headers)

    assert response.status_code == 200
    assert response.json()["matches_total"]["count"] == 1230
    assert response["Cache-Control"] == "public, max-age=300"
    assert response["ETag"]


def test_if_none_match_still_gets_a_304() -> None:
    etag = _get({})["ETag"]

    response = _get({"if-none-match": etag})

    assert response.status_code == 304
    assert response.content == b""
    assert response["ETag"] == etag
