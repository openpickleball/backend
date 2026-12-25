"""A partner's rating history item has no match field (#83).

The partner history never names a match, so its items must not carry a
``match`` field whose description says a match code may be shown. The
first-party history item keeps it. Made-up data only.
"""

import secrets
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.matches.tests.factories import MatchFactory
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import approved_application
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.tests.factories import make_history
from config.api import api

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _token() -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=approved_application(ScopeSet.READ_ONLY),
        scope=Scope.RATINGS_READ,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def test_partner_history_items_have_no_match_key() -> None:
    player = PlayerFactory.create()
    make_history(player)
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=MatchFactory.create(),
        delta=0.25,
    )

    response = Client().get(
        f"/api/v1/partner/players/{player.public_code}/rating-history",
        headers={"Authorization": f"Bearer {_token()}"},
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 2
    for item in items:
        assert "match" not in item
    assert {item["delta"] for item in items} == {None, 0.25}


def _item_schema(document: dict[str, Any], operation_id: str) -> dict[str, Any]:
    """The schema of one item of a paged operation's 200 answer."""

    def resolve(node: dict[str, Any]) -> dict[str, Any]:
        while "$ref" in node:
            node = document["components"]["schemas"][node["$ref"].split("/")[-1]]
        return node

    for operations in document["paths"].values():
        for operation in operations.values():
            if operation["operationId"] == operation_id:
                responses = operation["responses"]
                ok = responses[200] if 200 in responses else responses["200"]
                page = resolve(ok["content"]["application/json"]["schema"])
                return resolve(page["properties"]["items"]["items"])
    raise AssertionError(operation_id)


def test_the_partner_history_item_schema_has_no_match_property() -> None:
    document = api.get_openapi_schema(path_prefix="")

    partner = _item_schema(document, "list_partner_player_rating_history")
    first_party = _item_schema(document, "list_player_rating_history")

    assert "match" not in partner["properties"]
    assert "delta" in partner["properties"]
    assert "reliability" in partner["properties"]
    assert "match" in first_party["properties"]
