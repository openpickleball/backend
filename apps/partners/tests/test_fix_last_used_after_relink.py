"""An app linked again is not shown as used before it was linked (issue
#77).

Removing an app keeps its revoked refresh tokens until the daily sweep.
After the player links it again, ``last_used_at`` counts only token rows
made since the new link: none until the app exchanges its code, then the
new token pair's. Made-up data only.
"""

import pytest
from django.core.cache import cache
from oauth2_provider.models import get_access_token_model, get_refresh_token_model

from apps.partners import linked_apps
from apps.partners.models import LinkConsent
from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import (
    approved_code,
    exchange,
    player_tokens,
    signed_in,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()


def test_last_used_starts_again_after_a_relink() -> None:
    cache.clear()
    application = linking_application()
    account = PlayerFactory.create().account
    player_tokens(application, account)
    linked_apps.revoke_linked_app(account, application.client_id)

    code, verifier = approved_code(signed_in(account), application)

    [item] = linked_apps.linked_apps(account)
    assert (
        item.linked_at
        == LinkConsent.objects.get(account_id=account.pk).first_granted_at
    )
    assert item.last_used_at is None

    assert exchange(application, code, verifier).status_code == 200

    [item] = linked_apps.linked_apps(account)
    newest = max(
        AccessToken.objects.get(user_id=account.pk).created,
        RefreshToken.objects.get(user_id=account.pk, revoked__isnull=True).created,
    )
    assert item.last_used_at == newest
