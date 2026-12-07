"""A player's link sent while the app rotates its tokens is made (issue
#77).

``PartnerAuth`` accepts access token A; a refresh by the same app then
deletes A and stores a new pair before the link holds the Account. The
app is still linked, so the link is made. Made-up data only.
"""

import secrets
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import player_tokens
from apps.platform_links import services
from apps.platform_links.models import PlatformPlayerLink
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()


def test_a_link_racing_a_rotation_is_made(monkeypatch: pytest.MonkeyPatch) -> None:
    cache.clear()
    application = linking_application()
    account = PlayerFactory.create().account
    tokens = player_tokens(application, account)
    hold = services.hold_active_account

    def rotate_then_hold(account_id: Any) -> bool:
        # The refresh replaces token A before the link holds the Account.
        old = AccessToken.objects.get(user_id=account.pk)
        AccessToken.objects.create(
            application=application,
            user=account,
            token="",
            token_checksum=secrets.token_hex(32),
            expires=timezone.now() + timedelta(hours=1),
            scope=old.scope,
        )
        old.delete()
        return hold(account_id)

    monkeypatch.setattr(services, "hold_active_account", rotate_then_hold)

    response = Client().put(
        "/api/v1/me/platform-link",
        {"platform_player_id": "made-up-platform-player-11"},
        content_type="application/json",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )

    assert response.status_code == 201, response.content
    assert PlatformPlayerLink.objects.filter(player__account=account).exists()
