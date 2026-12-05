"""Which Players a response to a partner names (#32, ADR 0009).

A partner response names a Player, by OPEN Code or by platform player
ID, only when the Player is 18 or older, has a birth year and month, and
has an active Account. Every Player under 18, every Player whose birth
year and month were removed, and every Player whose Account is inactive
is left out of all partner sharing. ``shared_with_partners`` applies the
rule to a loaded Player, and ``shares_with_partners`` to the stored
values, so ``apps.platform_links.services.shared_platform_player_ids``
reads them in its own query and applies the same rule, never a copy.

A partner reads a Player's ratings (#83) only when the Player is shared
with partners and the stored ``rating_visibility`` is signed-in Accounts
(``ratings_shared_with_partners``); a history read also needs the stored
``rating_history_visibility`` (``rating_history_shared_with_partners``,
the newest history row is the current rating). ADR 0097 retired both
settings: first-party reads no longer read them, the API no longer offers
them, and nobody changes them. So these two functions read the values
stored when the Player was created (or last changed before ADR 0097),
frozen until a separate partner sharing decision: private for a player
created at 13 to 17, signed-in for one created as an adult. Nothing
widens them at 18, so neither answer changes on a birthday (ADR 0031, ADR
0086). A Player with no privacy row shares neither.
"""

from datetime import date

from apps.players.age import ADULT_AGE, age_limit_date, age_on
from apps.players.models import Player, PlayerPrivacy, Visibility


def shares_with_partners(
    *,
    account_is_active: bool,
    birth_year: int | None,
    birth_month: int | None,
    on: date | None = None,
) -> bool:
    """The partner sharing rule on stored values: the Account is active,
    the birth year and month are both set, and the Player is 18 or older
    on ``on`` (the age limit date by default, ``apps.players.age``)."""
    if not account_is_active or birth_year is None or birth_month is None:
        return False
    return age_on(birth_year, birth_month, on or age_limit_date()) >= ADULT_AGE


def shared_with_partners(player: Player, on: date | None = None) -> bool:
    """True when a partner response may name ``player`` by OPEN Code.

    The Player's Account is active, its birth year and month are both
    set, and it is 18 or older on ``on`` (the age limit date by default,
    ``apps.players.age``). Reads ``player.account``, so load it with the
    Player: this runs no query of its own.
    """
    return shares_with_partners(
        account_is_active=player.account.is_active,
        birth_year=player.birth_year,
        birth_month=player.birth_month,
        on=on,
    )


def ratings_shared_with_partners(player: Player) -> bool:
    """True when a partner may read ``player``'s current ratings.

    ``shared_with_partners`` holds and the Player's stored, deprecated
    ``rating_visibility`` (frozen since ADR 0097) is signed-in Accounts.
    Reads ``player.account`` and ``player.privacy``, so load both with the
    Player: this runs no query of its own.
    """
    privacy = _privacy(player)
    return (
        privacy is not None
        and shared_with_partners(player)
        and privacy.rating_visibility == Visibility.SIGNED_IN
    )


def rating_history_shared_with_partners(player: Player) -> bool:
    """True when a partner may read ``player``'s rating history.

    ``ratings_shared_with_partners`` holds and the Player's stored,
    deprecated ``rating_history_visibility`` (frozen since ADR 0097) is
    signed-in Accounts. No query of its own, like
    ``ratings_shared_with_partners``.
    """
    privacy = _privacy(player)
    return (
        privacy is not None
        and ratings_shared_with_partners(player)
        and privacy.rating_history_visibility == Visibility.SIGNED_IN
    )


def _privacy(player: Player) -> PlayerPrivacy | None:
    """The Player's privacy row, or None when it has none."""
    try:
        return player.privacy
    except PlayerPrivacy.DoesNotExist:
        return None
