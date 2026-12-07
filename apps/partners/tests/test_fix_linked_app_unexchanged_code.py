"""An app holding only an unexchanged code is a linked app (issue #77).

A consent page for a request made at or before the application's current
linking approval issues a code but records no Link Consent (ADR 0116). The
player must still see that app and be able to remove it, and removing it
must end the code. Made-up data only.
"""

import pytest
from django.core.cache import cache
from oauth2_provider.models import get_grant_model

from apps.partners import linked_apps
from apps.partners.models import LinkConsent
from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import approved_code, exchange, signed_in
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Grant = get_grant_model()


def test_an_app_with_only_a_code_is_listed_and_removed() -> None:
    cache.clear()
    application = linking_application()
    account = PlayerFactory.create().account
    code, verifier = approved_code(
        signed_in(account), application, scope="profile:read"
    )
    # As when the consent page's request predates the linking approval.
    LinkConsent.objects.filter(account_id=account.pk).delete()
    grant = Grant.objects.get(user_id=account.pk)

    [item] = linked_apps.linked_apps(account)

    assert item.application == application.client_id
    assert item.scopes == ["profile:read"]
    assert item.linked_at == grant.created

    linked_apps.revoke_linked_app(account, application.client_id)

    assert not Grant.objects.filter(user_id=account.pk).exists()
    response = exchange(application, code, verifier)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
