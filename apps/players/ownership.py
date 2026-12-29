"""The check that only a player changes their own Player (ADR 0009).

Apart from ``apps.players.services`` so that ``apps.players.memberships``,
which that module uses, can use it too.
"""

from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model

from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser, _User

_NOT_OWN_PLAYER = "Only the player can change their own Player."


class NotOwnPlayer(PermissionError):
    """The actor is not the Player's own active Account."""


def refuse_unless_owner(player: Player, actor: "_User | AnonymousUser | None") -> None:
    """A first check on the instances passed in, before any query."""
    if (
        actor is None
        or not actor.is_authenticated
        or not actor.is_active
        or actor.pk != player.account_id
    ):
        raise NotOwnPlayer(_NOT_OWN_PLAYER)


def lock_own_player(player: Player, actor: "_User | AnonymousUser | None") -> Player:
    """Lock and return the stored Player, if ``actor`` is its active Account.

    Call inside the transaction. The check uses the stored rows, so an
    instance changed in memory or loaded before a deactivation cannot pass.
    """
    # The Player alone: a row joined here would be the one from before a wait
    # for the lock, so ``locked.home_club`` is read after it, with a query of
    # its own.
    locked = Player.objects.select_for_update().filter(pk=player.pk).first()
    if locked is None:
        # Hard-deleted meanwhile.
        raise NotOwnPlayer(_NOT_OWN_PLAYER)
    if actor is None or actor.pk != locked.account_id:
        raise NotOwnPlayer(_NOT_OWN_PLAYER)
    owner_active = (
        get_user_model().objects.filter(pk=locked.account_id, is_active=True).exists()
    )
    if not owner_active:
        raise NotOwnPlayer(_NOT_OWN_PLAYER)
    return locked
