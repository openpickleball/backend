"""No shared cache may keep a card (issue #96).

A cache in front of OPEN that kept a ``public`` card would go on showing it
to new visitors after the player removed the app or deleted their Account.
Only the visitor's own browser may keep it, for five minutes. The neutral
card says the same, so the header does not tell the two apart.
"""

import pytest
from django.test import Client

from apps.embed.tests.cards import card_url, shown_player

pytestmark = pytest.mark.django_db


def test_only_a_browser_may_keep_a_card() -> None:
    for code in (shown_player().public_code, "zzz"):
        response = Client().get(card_url(code))

        assert response.status_code == 200
        assert response["Cache-Control"] == "private, max-age=300"
