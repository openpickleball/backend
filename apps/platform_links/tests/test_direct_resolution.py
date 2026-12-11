"""Platform player IDs on a match with no Event (#555, ADR 0128).

A direct match has no Organizer, so only the player's own Log in with
OPEN link (``oauth_linked``, #75) of the submitting application counts,
in the resolver and in the IDs a response shows. An Organizer's link
never does, even confirmed and not superseded. Made-up data only.
"""

import pytest

from apps.accounts.models import User
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.platform_links import services
from apps.platform_links.tests.conftest import PLATFORM_ID, Setup
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

OWN_ID = "made-up-own-4410"


def _organizer_link(s: Setup, player: Player, platform_player_id: str) -> None:
    """A confirmed, unsuperseded Organizer link."""
    services.create_link(
        s.member,
        s.organizer.pk,
        client_id=s.application.client_id,
        platform_player_id=platform_player_id,
        player_code=player.public_code,
    )
    services.confirm_link(
        s.member,
        s.organizer.pk,
        client_id=s.application.client_id,
        player_code=player.public_code,
        platform_player_id=platform_player_id,
    )


def _own_link(s: Setup, player: Player, platform_player_id: str) -> None:
    account = player.account
    assert isinstance(account, User)
    services.link_by_player_token(s.application, account, platform_player_id)


def test_the_players_own_link_resolves_with_no_organizer(setup: Setup) -> None:
    _own_link(setup, setup.player, OWN_ID)

    resolve = services.platform_player_resolver(setup.application)

    assert resolve(None, OWN_ID) == setup.player


def test_an_organizer_link_never_resolves_with_no_organizer(setup: Setup) -> None:
    _organizer_link(setup, setup.player, PLATFORM_ID)
    resolve = services.platform_player_resolver(setup.application)
    assert resolve(setup.organizer.pk, PLATFORM_ID) == setup.player

    assert resolve(None, PLATFORM_ID) is None


def test_another_applications_own_link_never_resolves(setup: Setup) -> None:
    other = PartnerApplicationFactory.create()
    account = setup.player.account
    assert isinstance(account, User)
    services.link_by_player_token(other, account, OWN_ID)

    resolve = services.platform_player_resolver(setup.application)

    assert resolve(None, OWN_ID) is None


def test_an_inactive_account_never_resolves_with_no_organizer(setup: Setup) -> None:
    _own_link(setup, setup.player, OWN_ID)
    account = setup.player.account
    assert isinstance(account, User)
    account.is_active = False
    account.save(update_fields=["is_active"])

    resolve = services.platform_player_resolver(setup.application)

    assert resolve(None, OWN_ID) is None


def test_shared_ids_under_no_organizer_are_the_players_own(setup: Setup) -> None:
    linked_by_organizer = PlayerFactory.create()
    _organizer_link(setup, linked_by_organizer, PLATFORM_ID)
    _own_link(setup, setup.player, OWN_ID)

    shared = services.shared_platform_player_ids_by_organizer(
        setup.application, {None: [setup.player, linked_by_organizer]}
    )

    assert shared == {(None, setup.player.pk): OWN_ID}


def test_shared_ids_keep_each_key_apart(setup: Setup) -> None:
    linked_by_organizer = PlayerFactory.create()
    _organizer_link(setup, linked_by_organizer, PLATFORM_ID)
    _own_link(setup, setup.player, OWN_ID)

    shared = services.shared_platform_player_ids_by_organizer(
        setup.application,
        {
            None: [setup.player, linked_by_organizer],
            setup.organizer.pk: [setup.player, linked_by_organizer],
        },
    )

    assert shared == {
        (None, setup.player.pk): OWN_ID,
        (setup.organizer.pk, setup.player.pk): OWN_ID,
        (setup.organizer.pk, linked_by_organizer.pk): PLATFORM_ID,
    }
