"""The consent page says ``eligibility:read`` gives out the OPEN player ID
(issue #563).

``GET /api/v1/me/eligibility`` returns the player's OPEN Code beside the
age and gender division, and a platform may ask for ``eligibility:read``
alone. Then no other scope's text tells the player that the platform
learns who they are, so this one must. Made-up data only.
"""

import pytest
from django.core.cache import cache

from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import (
    authorize_url,
    consent_handle,
    link_request,
    signed_in,
)
from apps.players.tests.factories import PlayerFactory


@pytest.mark.django_db
def test_the_consent_page_for_eligibility_alone_names_the_player_id() -> None:
    cache.clear()
    client = signed_in(PlayerFactory.create().account)
    url = authorize_url(linking_application(), scope="eligibility:read")

    response = link_request(client, consent_handle(client.get(url)))

    assert response.status_code == 200
    (shown,) = response.json()["scopes"]
    assert shown["scope"] == "eligibility:read"
    assert "OPEN player ID" in shown["description"]
    assert "age" in shown["description"]
    assert "gender" in shown["description"]
    assert "division" not in shown["description"]
