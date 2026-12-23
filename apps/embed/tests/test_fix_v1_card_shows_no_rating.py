"""The v1 card shows no rating to anyone (issue #717, ADR 0149).

Its address names only a player, so any website could show that player's
ratings, and OPEN could not tell which site it was. Every code now gets the
neutral card. Made-up data only.
"""

import pytest
from django.test import Client

from apps.embed.tests.cards import shown_player

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("query", ["", "?theme=dark&size=full"])
def test_a_player_whose_card_was_on_shows_no_rating(query: str) -> None:
    code = shown_player().public_code
    client = Client()

    shown = client.get(f"/embed/v1/players/{code}/card{query}")
    unknown = client.get(f"/embed/v1/players/unknown/card{query}")

    assert shown.status_code == 200
    assert b"3.51" not in shown.content
    assert code.encode() not in shown.content
    assert b"Rating not available" in shown.content
    assert shown.content == unknown.content
