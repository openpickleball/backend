"""Which Players a response to a partner names (#32, ADR 0009).

A partner response names a Player, by OPEN Code or by platform player
ID, only when the Player is 18 or older, has a birth year and month, and
has an active Account. Every Player under 18, every Player whose birth
year and month were removed, and every Player whose Account is inactive
is left out of all partner sharing. ``shared_with_partners`` applies the
rule to a loaded Player, and ``shares_with_partners`` to the stored
values, so ``apps.platform_links.services.shared_platform_player_ids``
reads them in its own query and applies the same rule, never a copy.
"""

from datetime import date

from apps.players.age import ADULT_AGE, age_limit_date, age_on
from apps.players.models import Player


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
