"""An app linked again after its removal shows the new link's date (issue
#77).

Removing an app revokes its refresh tokens and keeps them for reuse
detection until the daily sweep. When the player links the app again
within that time, ``linked_at`` is the new Link Consent's
``first_granted_at``, not the kept rows' older dates. Made-up data only.
"""

import pytest
from django.core.cache import cache

from apps.partners import linked_apps
from apps.partners.models import LinkConsent
from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import player_tokens
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def test_linking_again_after_removal_shows_the_new_consent_date() -> None:
    cache.clear()
    application = linking_application()
    account = PlayerFactory.create().account
    player_tokens(application, account)
    linked_apps.revoke_linked_app(account, application.client_id)

    player_tokens(application, account)

    consent = LinkConsent.objects.get(account_id=account.pk)
    [item] = linked_apps.linked_apps(account)
    assert item.linked_at == consent.first_granted_at
