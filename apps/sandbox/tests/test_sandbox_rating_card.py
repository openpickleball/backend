"""One seeded player's public rating card in the sandbox (#96, ADR 0140).

So a partner can see a card with ratings on it, and the neutral card for
everyone else. Made-up data only.
"""

from collections.abc import Iterator
from io import StringIO

import pytest
from django.core.management import call_command
from django.test import override_settings

from apps.audit.models import AuditAction, AuditEvent
from apps.platform_links.models import PlatformPlayerLink
from apps.players.models import Player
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
