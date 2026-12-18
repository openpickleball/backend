"""Who the public rating card shows (issue #96, ADR 0140).

The rating card (``apps.embed``) is the one place a rating is shown
without sign-in. ``public_card_shown`` is the one rule that decides it, and
``is_known_adult`` the one age check, shared with ``update_privacy()``,
which refuses turning the setting on for anyone else. Both fail closed.
"""

from apps.players.age import is_adult
from apps.players.models import Player


def is_known_adult(player: Player) -> bool:
    """Whether the player is known to be 18 or older on the age limit date.

    False without a valid birth year and month: they are NULL after a
    removal. Not the opposite of ``is_name_format_locked``, which is False
    for a player under 13.
    """
    year, month = player.birth_year, player.birth_month
    # An exact type check: a bool is an int too.
    if type(year) is not int or type(month) is not int:
        return False
    return 1 <= month <= 12 and is_adult(year, month)


def public_card_shown(player: Player) -> bool:
    """Whether anyone on the internet may see ``player``'s ratings on the card.

    The Account is active, the player turned ``public_card`` on, and they
    are known to be an adult now, whatever is stored. Load ``player`` with
    its ``account`` and ``privacy``.
    """
    return (
        player.account.is_active is True
        and player.privacy.public_card is True
        and is_known_adult(player)
    )
