"""A refresh validated before a player removes the app gets no token
(issue #77, ADR 0117).

django-oauth-toolkit checks the refresh token before OPEN's validator
holds the Account, and its save does not check ``revoked`` again. A
removal that commits between the two must still leave the app with no
token: the refresh is refused with ``invalid_grant``. Made-up data only.
"""

from typing import Any

import pytest
from django.core.cache import cache
from oauth2_provider.models import get_access_token_model
from oauth2_provider.oauth2_validators import OAuth2Validator

from apps.partners import linked_apps
from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import player_tokens, refresh
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()


def test_a_refresh_racing_a_removal_gets_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache.clear()
    application = linking_application()
    account = PlayerFactory.create().account
    tokens = player_tokens(application, account)
    checked = OAuth2Validator.validate_refresh_token

    def check_then_remove(self: Any, *args: Any, **kwargs: Any) -> bool:
        valid: bool = checked(self, *args, **kwargs)
        # The player removes the app after the check, before the hold.
        linked_apps.revoke_linked_app(account, application.client_id)
        return valid

    monkeypatch.setattr(OAuth2Validator, "validate_refresh_token", check_then_remove)

    response = refresh(application, tokens["refresh_token"])

    assert response.status_code == 400, response.content
    assert response.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.filter(user_id=account.pk).exists()
