"""Which Players a response to a partner names (#32, ADR 0009, ADR 0123).

A partner response names a Player, by OPEN Code or by platform player
ID, only when the Player has an active Account and a birth year and month
that were not removed (#190, ADR 0059). A player aged 13 to 17 is shared
like an adult (ADR 0123): their before-18 privacy settings change what
other players see in OPEN, not what a partner sees, which is only the
OPEN Code, ratings, and the platform's own player ID, and, with the
player's own token holding ``eligibility:read``, their age and gender
division (ADR 0132). Every Player whose
birth year and month were removed, and every Player whose Account is
inactive, is left out of all partner sharing. So is a Player whose stored
birth year and month make them under 13, a wrong value found before the
moderator removes it (ADR 0059): the under-13 rule never loosens.
``shared_with_partners`` applies the rule to a loaded Player, and
``shares_with_partners`` to the stored values, so
``apps.platform_links.services.shared_platform_player_ids`` reads them in
its own query and applies the same rule, never a copy.

A partner reads a Player's ratings (#83) and rating history whenever the
Player is shared with partners (``ratings_shared_with_partners``,
``rating_history_shared_with_partners``). ADR 0097 retired the
``rating_visibility`` and ``rating_history_visibility`` settings: every
signed-in Account sees both. ADR 0123 stops reading their stored values
for partners too, so a partner never sees more than a signed-in Account,
and nothing changes on a birthday (ADR 0031).
"""

from datetime import date

from apps.players.age import is_old_enough
from apps.players.models import Player


def shares_with_partners(
    *,
    account_is_active: bool,
    birth_year: int | None,
    birth_month: int | None,
    on: date | None = None,
) -> bool:
    """The partner sharing rule on stored values: the Account is active,
    the birth year and month are both set, and they make the Player at
    least 13 on ``on`` (the age limit date by default, ``apps.players.
    age``). A player aged 13 to 17 is shared like an adult (ADR 0123)."""
    if not account_is_active or birth_year is None or birth_month is None:
        return False
    return is_old_enough(birth_year, birth_month, on)


def shared_with_partners(player: Player, on: date | None = None) -> bool:
    """True when a partner response may name ``player`` by OPEN Code.

    The Player's Account is active and its birth year and month are both
    set and at least 13 years back on ``on`` (the age limit date by
    default). Reads ``player.account``, so load it with the Player: this
    runs no query of its own.
    """
    return shares_with_partners(
        account_is_active=player.account.is_active,
        birth_year=player.birth_year,
        birth_month=player.birth_month,
        on=on,
    )


def ratings_shared_with_partners(player: Player) -> bool:
    """True when a partner may read ``player``'s current ratings: exactly
    ``shared_with_partners`` (ADR 0123). The stored, deprecated
    ``rating_visibility`` is not read. No query of its own."""
    return shared_with_partners(player)


def rating_history_shared_with_partners(player: Player) -> bool:
    """True when a partner may read ``player``'s rating history: exactly
    ``shared_with_partners`` (ADR 0123). The stored, deprecated
    ``rating_history_visibility`` is not read. No query of its own."""
    return shared_with_partners(player)
