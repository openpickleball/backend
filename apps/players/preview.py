"""A player previews their own profile as other players see it (#440).

Eight player reads take an optional query option ``view_as`` whose only
value is ``signed_in``: the profile, the current ratings, the peak
ratings, the rating history, the stats, the partner records, the
head-to-head record, and the match history. With the caller's own Player's code, the read answers
exactly as it answers another signed-in, active Account that is not the
player's and played in none of the matches. The same view code builds
that answer: ``read_viewer`` hands it a stand-in for such an Account
(``another_signed_in_account``) in place of the caller, so the preview
can never show more than the real view, and there is no second copy of
the rules.

Any other well-formed code (another player's, an unknown one, or any
code when the caller has no Player) gets one fixed 422 on
``query.view_as``, decided from the request and the caller's own Player
alone, before the code is looked up, so it never reveals whether a
record has the code (CLAUDE.md, API). A preview records no Audit Event,
like the reads themselves.
"""

from enum import StrEnum
from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from ninja.errors import ValidationError as NinjaValidationError

from apps.players.models import Player

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


class ViewAs(StrEnum):
    """Whom a read answers as, in place of the caller."""

    SIGNED_IN = "signed_in"


VIEW_AS_DESCRIPTION = (
    "Preview your own player as other players see it. With signed_in, the "
    "answer is what another signed-in player who played none of your "
    "matches gets. Only for your own player's code: any other code gets "
    "422 on view_as."
)
# Fixed text, never a submitted value.
VIEW_AS_NOT_OWN_MESSAGE = "You can only preview your own player."
VIEW_AS_NOT_OWN_CODE = "not_own_player"
# Row id 0: an identity column never issues it, so it matches no Account,
# Player, participant, or Organizer member.
_STAND_IN_PK = 0


def another_signed_in_account() -> "_User":
    """A stand-in for an active Account that is not the player's and
    played in none of the matches.

    It is never saved. Its ``pk`` is 0, not None, so a check such as
    ``viewer.pk == player.account_id`` is false for every player, and a
    filter on it matches no row. Every rule in the eight reads compares
    ``viewer.pk`` or reads ``is_active`` and ``is_authenticated``, so it
    gets the least a signed-in, active, unrelated Account gets.
    """
    account = get_user_model()(pk=_STAND_IN_PK, is_active=True)
    # Not a new row: Django refuses some lookups on an unsaved instance.
    account._state.adding = False
    return account


def read_viewer(account: "_User", code: str, view_as: ViewAs | None) -> "_User":
    """The Account a player read answers as.

    ``account`` itself without ``view_as``. With it, the stand-in from
    ``another_signed_in_account`` when ``code`` is ``account``'s own
    Player's OPEN Code, and otherwise the fixed 422 on ``query.view_as``.
    Call it before the code is looked up.
    """
    if view_as is None:
        return account
    if not Player.objects.filter(account_id=account.pk, public_code=code).exists():
        raise NinjaValidationError(
            [
                {
                    "loc": ("query", "view_as"),
                    "type": VIEW_AS_NOT_OWN_CODE,
                    "msg": VIEW_AS_NOT_OWN_MESSAGE,
                }
            ]
        )
    return another_signed_in_account()
