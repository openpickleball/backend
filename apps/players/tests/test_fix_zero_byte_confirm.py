"""A create with no body at all confirms the stored details (#476 review).

ADR 0094: a create with no profile field confirms the stored row. A
request that sends no body bytes is such a create, on both clients'
transport (a signed-in Django session here). Made-up data only.
"""

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.players.models import Player, SignupHold
from apps.players.signup import SignupDetails, store_signup_hold

pytestmark = pytest.mark.django_db


def test_a_create_with_no_body_confirms_the_row() -> None:
    account = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, primary=True, verified=True
    )
    store_signup_hold(
        account, SignupDetails(1984, 4, "womens", "Made", "Upnorth", "", "")
    )
    client = Client()
    client.force_login(account)

    response = client.post("/api/v1/me/player", b"", content_type="application/json")

    assert response.status_code == 201, response.content
    player = Player.objects.get()
    assert (player.first_name, player.last_name) == ("Made", "Upnorth")
    assert not SignupHold.objects.exists()
