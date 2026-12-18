"""One seeded player's public rating card in the sandbox (#96, ADR 0140).

So a partner can see a card with ratings on it, and the neutral card for
everyone else. Made-up data only.
"""

from collections.abc import Iterator
from io import StringIO

import pytest
from django.core.management import call_command
from django.test import Client, override_settings

from apps.audit.models import AuditAction, AuditEvent
from apps.platform_links.models import PlatformPlayerLink
from apps.players.models import Player
from apps.players.services import update_privacy
from apps.sandbox import seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]


def _setup() -> str:
    out = StringIO()
    call_command("sandbox_setup", stdout=out)
    return out.getvalue()


@pytest.fixture
def seeded() -> Iterator[str]:
    with override_settings(OPEN_SANDBOX=True, DEBUG=True):
        yield _setup()


def _card_player() -> Player:
    return (
        PlatformPlayerLink.objects.select_related("player__account", "player__privacy")
        .get(platform_player_id=seed.SANDBOX_CARD_PLAYER)
        .player
    )


def test_only_that_player_turned_the_card_on(seeded: str) -> None:
    player = _card_player()

    assert list(Player.objects.filter(privacy__public_card=True)) == [player]
    # Through the same service a player's own change takes.
    [event] = AuditEvent.objects.filter(action=AuditAction.PRIVACY_CHANGE)
    assert event.actor_user_id == player.account_id


def test_the_setup_prints_a_card_that_shows_both_ratings(seeded: str) -> None:
    [line] = [x for x in seeded.splitlines() if x.startswith("Rating card:")]
    url = line.split()[-1]
    code = _card_player().public_code
    assert url == f"http://localhost:8000/embed/v1/players/{code}/card"

    body = Client().get(url.removeprefix(seed.SANDBOX_BASE_URL)).content.decode()

    assert code in body
    assert "Singles" in body
    assert "Doubles" in body


def test_the_setup_prints_no_card_once_the_player_turned_it_off(seeded: str) -> None:
    player = _card_player()
    update_privacy(player=player, actor=player.account, changes={"public_card": False})

    assert "Rating card:" not in _setup()
