"""One seeded player's rating card in the sandbox (#96, ADR 0149).

So a partner can see a card with ratings on it on their own page, and the
neutral card for everyone else. Made-up data only.
"""

from collections.abc import Iterator
from io import StringIO

import pytest
from django.core.management import call_command
from django.test import Client, override_settings

from apps.embed.cards import card_token
from apps.partners.models import LinkConsent, PartnerApplication
from apps.platform_links.models import LinkSource, PlatformPlayerLink
from apps.players.models import Player
from apps.sandbox import seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]


def _setup() -> str:
    out = StringIO()
    call_command("sandbox_setup", stdout=out)
    return out.getvalue()


@pytest.fixture
def seeded() -> Iterator[str]:
    # As sandbox/compose.yaml runs it.
    with override_settings(OPEN_SANDBOX=True, DEBUG=True, RATING_CARDS_ENABLED=True):
        yield _setup()


def _player(platform_id: str) -> Player:
    return (
        PlatformPlayerLink.objects.select_related("player")
        .get(platform_player_id=platform_id, source=LinkSource.ORGANIZER_CONFIRMED)
        .player
    )


def test_only_that_player_links_the_app_and_only_for_ratings(seeded: str) -> None:
    # So the consent page still asks for everything else.
    [consent] = LinkConsent.objects.all()

    assert consent.account_id == _player(seed.SANDBOX_CARD_PLAYER).account_id
    assert consent.scope == "ratings:read"


def test_the_card_shows_on_the_sandbox_page_and_for_no_other_player(
    seeded: str,
) -> None:
    client = Client()
    shown, hidden = (
        client.get(
            "/embed/v2/cards/"
            + card_token(seed.SANDBOX_CLIENT_ID, _player(platform_id).public_code)
        )
        for platform_id in (seed.SANDBOX_CARD_PLAYER, "sandbox-player-2")
    )

    assert b"Rating not available" not in shown.content
    assert b"Reliability" in shown.content
    assert b"Rating not available" in hidden.content
    for card in (shown, hidden):
        assert (
            f"frame-ancestors {seed.SANDBOX_CARD_ORIGIN}"
            in card["Content-Security-Policy"]
        )


def test_the_setup_prints_how_to_get_the_card(seeded: str) -> None:
    code = _player(seed.SANDBOX_CARD_PLAYER).public_code

    # The address itself lasts an hour, so it is never printed.
    line = (
        f"Rating card:    POST {seed.SANDBOX_BASE_URL}/api/v1/rating-cards for "
        f"{code}, shown on {seed.SANDBOX_CARD_ORIGIN}\n"
    )
    assert line in seeded
    assert line in _setup()
    assert "/embed/" not in seeded


def test_a_sandbox_seeded_before_it_says_to_reset(seeded: str) -> None:
    PartnerApplication.objects.update(card_origins="")

    out = _setup()

    assert "Rating card: not set up in this sandbox. Reset it" in out
    assert "/api/v1/rating-cards" not in out


def test_a_deleted_card_player_needs_a_reset(seeded: str) -> None:
    PlatformPlayerLink.objects.filter(
        platform_player_id=seed.SANDBOX_CARD_PLAYER
    ).delete()

    assert "Rating card:    (Account deleted: reset to restore)" in _setup()
