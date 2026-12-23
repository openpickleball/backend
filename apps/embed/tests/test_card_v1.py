"""The v1 card, ``/embed/v1/players/{code}/card`` (issue #717, ADR 0149).

It is the neutral card for every code, so a page that still uses it does not
break. ``test_fix_v1_card_shows_no_rating.py`` holds that a player who had it
on shows nothing.
"""

import pytest
from django.test import Client, override_settings

from apps.embed.tests.cards import shown_player


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("code", ["P-AAAA-AAAA", "zzz", "P-%00%3Cb%3E"])
def test_every_code_gets_the_neutral_card_with_no_query(code: str, *, on: bool) -> None:
    # No ``django_db`` mark: a query would fail the test.
    with override_settings(RATING_CARDS_ENABLED=on):
        response = Client().get(f"/embed/v1/players/{code}/card?theme=dark")

    assert response.status_code == 200
    assert b"Rating not available" in response.content
    assert b'class="theme-dark size-compact"' in response.content
    assert response["Cache-Control"] == "private, max-age=300"
    assert "frame-ancestors *" in response["Content-Security-Policy"]
    assert "Vary" not in response


@pytest.mark.django_db
def test_a_player_who_linked_an_app_shows_nothing_either() -> None:
    code = shown_player().public_code

    body = Client().get(f"/embed/v1/players/{code}/card").content

    assert body == Client().get("/embed/v1/players/zzz/card").content
