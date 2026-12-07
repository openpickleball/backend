"""When an app was linked does not move forward when its tokens rotate
(issue #77).

A refresh deletes the old access token and revokes the old refresh token.
``linked_at`` must still be the first token the Account got from the
app, not the newest live one. Made-up data only.
"""

import pytest
from django.core.cache import cache
from oauth2_provider.models import get_access_token_model, get_refresh_token_model

from apps.partners import linked_apps
from apps.partners.models import LinkConsent
from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import player_tokens, refresh
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()


def test_linked_at_stays_at_the_first_token_after_a_refresh() -> None:
    cache.clear()
    application = linking_application()
    account = PlayerFactory.create().account
    tokens = player_tokens(application, account)
    LinkConsent.objects.filter(account_id=account.pk).delete()
    first = RefreshToken.objects.get(user_id=account.pk).created

    assert refresh(application, tokens["refresh_token"]).status_code == 200

    [item] = linked_apps.linked_apps(account)
    newest = AccessToken.objects.get(user_id=account.pk).created
    assert item.linked_at <= first
    assert item.linked_at < newest
