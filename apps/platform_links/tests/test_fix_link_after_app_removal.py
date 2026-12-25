"""A platform link sent with a token the player removes meanwhile is not
made (issue #77, ADR 0117).

``PartnerAuth`` accepts the token before ``link_by_player_token`` holds
the Account. A removal of the app that commits between the two deletes
the token; the link must not be made after it, or the removed app keeps
the player's link. Made-up data only.
"""

from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.partners import linked_apps
from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import player_tokens
from apps.platform_links import services
from apps.platform_links.models import PlatformPlayerLink
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def test_a_link_racing_a_removal_is_not_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache.clear()
    application = linking_application()
    account = PlayerFactory.create().account
    tokens = player_tokens(application, account)
    hold = services.hold_active_account

    def remove_then_hold(account_id: Any) -> bool:
        # The player removes the app after the token was accepted, before
        # the link holds the Account.
        linked_apps.revoke_linked_app(account, application.client_id)
        return hold(account_id)

    monkeypatch.setattr(services, "hold_active_account", remove_then_hold)

    response = Client().put(
        "/api/v1/me/platform-link",
        {"platform_player_id": "made-up-platform-player-9"},
        content_type="application/json",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )

    assert response.status_code == 403, response.content
    assert response.json()["code"] == "player_token_required"
    assert not PlatformPlayerLink.objects.exists()
