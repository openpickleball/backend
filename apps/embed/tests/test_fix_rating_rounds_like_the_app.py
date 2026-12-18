"""The card rounds a rating exactly as the OPEN app does (issue #96).

The app shows ``value.toFixed(2)``, which works on the float's exact value
and rounds an exact tie up. Python's ``.2f`` rounds a tie to the even digit,
so a stored 4.125 was 4.12 on the card and 4.13 in the app. Each expected
text below is what ``toFixed(2)`` gives in Node.
"""

import re

import pytest
from django.test import Client

from apps.embed.tests.cards import add_rating, card_url, turn_card_on
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        (4.125, "4.13"),
        (3.625, "3.63"),
        (4.375, "4.38"),
        # Stored as slightly less than 4.005, so it is not a tie.
        (4.005, "4.00"),
        (4.0, "4.00"),
    ],
)
def test_the_card_shows_the_number_the_app_shows(stored: float, shown: str) -> None:
    player = turn_card_on(PlayerFactory.create())
    add_rating(player, rating=stored)

    html = Client().get(card_url(player.public_code)).content.decode()

    assert re.findall(r'<p class="value">([\d.]+)', html) == [shown]
