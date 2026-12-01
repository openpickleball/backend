"""Which Players' ratings a partner may read (#83). Made-up data only.

A partner sees a Player's current ratings only when the partner sharing
rule allows the Player (an active Account, a birth year and month, 18 or
older) and the Player's ``rating_visibility`` is signed-in Accounts, so a
partner never sees more than a signed-in Account. Rating history also
needs ``rating_history_visibility`` at signed-in Accounts.
"""

import pytest

from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.sharing import (
    rating_history_shared_with_partners,
    ratings_shared_with_partners,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def _loaded(player: Player) -> Player:
    return Player.objects.select_related("account", "privacy").get(pk=player.pk)


def _set(player: Player, **values: str) -> None:
    PlayerPrivacy.objects.filter(player=player).update(**values)


def test_an_adult_with_signed_in_settings_shares_ratings_and_history() -> None:
    player = PlayerFactory.create()

    loaded = _loaded(player)

    assert ratings_shared_with_partners(loaded) is True
    assert rating_history_shared_with_partners(loaded) is True


def test_a_private_rating_visibility_shares_neither() -> None:
    player = PlayerFactory.create()
    _set(player, rating_visibility=Visibility.PRIVATE)

    loaded = _loaded(player)

    assert ratings_shared_with_partners(loaded) is False
    assert rating_history_shared_with_partners(loaded) is False


def test_a_private_rating_history_keeps_the_ratings_shared() -> None:
    player = PlayerFactory.create()
    _set(player, rating_history_visibility=Visibility.PRIVATE)

    loaded = _loaded(player)

    assert ratings_shared_with_partners(loaded) is True
    assert rating_history_shared_with_partners(loaded) is False


def test_a_minor_shares_nothing_even_with_signed_in_settings() -> None:
    minor = PlayerFactory.create(minor=True)
    _set(
        minor,
        rating_visibility=Visibility.SIGNED_IN,
        rating_history_visibility=Visibility.SIGNED_IN,
    )

    loaded = _loaded(minor)

    assert ratings_shared_with_partners(loaded) is False
    assert rating_history_shared_with_partners(loaded) is False


def test_removed_birth_data_shares_nothing() -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)

    loaded = _loaded(player)

    assert ratings_shared_with_partners(loaded) is False
    assert rating_history_shared_with_partners(loaded) is False


def test_an_inactive_account_shares_nothing() -> None:
    player = PlayerFactory.create()
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])

    loaded = _loaded(player)

    assert ratings_shared_with_partners(loaded) is False
    assert rating_history_shared_with_partners(loaded) is False


def test_a_player_without_a_privacy_row_shares_nothing() -> None:
    player = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=player).delete()

    loaded = Player.objects.select_related("account").get(pk=player.pk)

    assert ratings_shared_with_partners(loaded) is False
    assert rating_history_shared_with_partners(loaded) is False
