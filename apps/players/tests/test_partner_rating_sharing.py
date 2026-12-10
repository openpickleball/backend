"""Which Players' ratings a partner may read (#83). Made-up data only.

A partner sees a Player's current ratings and rating history when the
partner sharing rule allows the Player: an active Account and a birth
year and month. A player aged 13 to 17 is shared like an adult (ADR
0123). The deprecated ``rating_visibility`` and
``rating_history_visibility`` values are no longer read (ADR 0097, ADR
0123): a signed-in Account sees both, so a partner never sees more.
"""

import pytest

from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.sharing import (
    rating_history_shared_with_partners,
    ratings_shared_with_partners,
    shares_with_partners,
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


def test_a_stored_private_rating_visibility_is_not_read() -> None:
    player = PlayerFactory.create()
    _set(
        player,
        rating_visibility=Visibility.PRIVATE,
        rating_history_visibility=Visibility.PRIVATE,
    )

    loaded = _loaded(player)

    assert ratings_shared_with_partners(loaded) is True
    assert rating_history_shared_with_partners(loaded) is True


def test_a_player_aged_13_to_17_shares_ratings_and_history() -> None:
    # Created at 13 to 17, so the stored deprecated values are private.
    minor = PlayerFactory.create(minor=True)
    privacy = PlayerPrivacy.objects.get(player=minor)
    assert privacy.rating_visibility == Visibility.PRIVATE
    assert privacy.rating_history_visibility == Visibility.PRIVATE

    loaded = _loaded(minor)

    assert ratings_shared_with_partners(loaded) is True
    assert rating_history_shared_with_partners(loaded) is True


def test_a_player_aged_13_to_17_with_removed_birth_data_shares_nothing() -> None:
    minor = PlayerFactory.create(minor=True)
    Player.objects.filter(pk=minor.pk).update(birth_year=None, birth_month=None)

    loaded = _loaded(minor)

    assert ratings_shared_with_partners(loaded) is False
    assert rating_history_shared_with_partners(loaded) is False


def test_a_player_aged_13_to_17_with_an_inactive_account_shares_nothing() -> None:
    minor = PlayerFactory.create(minor=True)
    minor.account.is_active = False
    minor.account.save(update_fields=["is_active"])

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


def test_the_privacy_row_is_not_needed() -> None:
    player = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=player).delete()

    loaded = Player.objects.select_related("account").get(pk=player.pk)

    assert ratings_shared_with_partners(loaded) is True
    assert rating_history_shared_with_partners(loaded) is True


@pytest.mark.parametrize(
    ("birth_year", "birth_month"),
    [(None, 6), (1990, None), (2011, None), (None, None)],
)
def test_one_removed_birth_value_is_enough_to_share_nothing(
    birth_year: int | None, birth_month: int | None
) -> None:
    assert (
        shares_with_partners(
            account_is_active=True, birth_year=birth_year, birth_month=birth_month
        )
        is False
    )


@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_a_loaded_player_with_one_removed_birth_value_shares_nothing(
    field: str,
) -> None:
    player = PlayerFactory.create(minor=True)
    Player.objects.filter(pk=player.pk).update(**{field: None})

    loaded = _loaded(player)

    assert ratings_shared_with_partners(loaded) is False
    assert rating_history_shared_with_partners(loaded) is False
