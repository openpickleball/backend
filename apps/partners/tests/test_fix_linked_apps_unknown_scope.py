"""The linked apps list survives a stored scope that is not a linking
scope (issue #77).

A platform's token for a player holds linking scopes only, but a row
with another scope must not fail the whole list. Made-up data only.
"""

import secrets
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import signed_in
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()


def test_a_token_with_a_scope_outside_the_linking_scopes_is_listed() -> None:
    cache.clear()
    application = linking_application()
    account = PlayerFactory.create().account
    AccessToken.objects.create(
        application=application,
        user=account,
        token="",
        token_checksum=secrets.token_hex(32),
        expires=timezone.now() + timedelta(hours=1),
        scope="matches:write",
    )
    client = signed_in(account)
    client.raise_request_exception = False

    response = client.get("/api/v1/me/linked-apps")

    assert response.status_code == 200, response.content
    [item] = response.json()
    [scope] = item["scopes"]
    assert scope["scope"] == "matches:write"
    assert scope["description"]
