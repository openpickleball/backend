"""Which Players a response to a partner names (#32, ADR 0009).

A partner response names a Player only when the Player is 18 or older,
has a birth year and month, and has an active Account. Players aged 13
to 17, Players whose birth year and month were removed, and Players
whose Account is inactive are left out of all partner sharing.
``apps.platform_links.services.shared_platform_player_ids`` leaves out
only the last three groups, not a Player under 13 who has birth data, so
the partner reads (``apps.matches.partner_reads``) also require
``shared_with_partners`` before they show a platform player ID.
"""

from datetime import date

from apps.players.age import ADULT_AGE, age_limit_date, age_on
from apps.players.models import Player


def shared_with_partners(player: Player, on: date | None = None) -> bool:
    """True when a partner response may name ``player`` by OPEN Code.

    The Player's Account is active, its birth year and month are both
    set, and it is 18 or older on ``on`` (the age limit date by default,
    ``apps.players.age``). Reads ``player.account``, so load it with the
    Player: this runs no query of its own.
    """
    year, month = player.birth_year, player.birth_month
    if not player.account.is_active or year is None or month is None:
        return False
    return age_on(year, month, on or age_limit_date()) >= ADULT_AGE
