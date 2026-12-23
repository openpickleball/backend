"""A player's match list, with the rating change of each match (#787).

``list_player_matches`` returns ``PlayerMatchOut``: the ``MatchOut`` every
match response shows, plus ``rating_change``, the change the match made to
the listed player's own rating as their rating history stores it
(``apps.ratings.match_changes``, ADR 0156). It is never the viewer's, also
when the viewer played in the match. The signed-in player's own list and
the single-match read carry the viewer's change instead
(``apps.matches.my_matches``).

It lives apart from ``apps.matches.schemas`` because it imports
``apps.ratings``, whose schemas import that module.
"""

from typing import TYPE_CHECKING, Any

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Field
from ninja.pagination import LimitOffsetPagination

from apps.matches.models import Match
from apps.matches.pagination import (
    READ_PLAYER_ATTRIBUTE,
    MatchHistoryPagination,
    _page_viewer,
)
from apps.matches.schemas import MatchOut, match_out
from apps.players.models import Player
from apps.ratings.match_changes import player_rating_changes
from apps.ratings.models import RatingHistory
from apps.ratings.schemas import MatchRatingChangeOut, match_rating_change_out

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


class PlayerMatchOut(MatchOut):
    """A match on a player's match list, with the change it made to that
    player's rating.

    ``rating_change`` is the listed player's change, never the viewer's. It
    is null when no change can be shown, which does not mean that the
    rating stayed the same: a match that left it the same has a delta of 0.
    """

    rating_change: MatchRatingChangeOut | None = Field(
        description=(
            "The change this match made to the rating of the player whose "
            "list this is, never your own unless the list is yours: in "
            "singles for a singles match, and in overall doubles for every "
            "doubles match (plain, mixed, men's, or women's). It is the delta "
            "stored in the player's rating history for this match's live "
            "update in that rating format, never worked out again, and it is "
            "0 when the match left the rating the same. Null when no change "
            "can be shown: the match does not count now (pending, disputed, "
            "voided, or on hold), no live update of the player's rating in "
            "that format names it (not applied yet, or rated only by a replay "
            "of the ledger, whose changes name no match for now), or, for "
            "anyone but the player, another player in the match has an "
            "inactive Account. Null never means that the rating did not "
            "change."
        )
    )


class PlayerMatchPagination(MatchHistoryPagination):
    """``MatchHistoryPagination`` whose items are ``PlayerMatchOut``.

    The view sets the listed Player in ``READ_PLAYER_ATTRIBUTE``. A view
    that does not is an error, never a page of the viewer's own changes.
    Each page's rating changes are read in one query
    (``player_rating_changes``), however many matches the page holds.
    """

    def paginate_queryset(
        self,
        queryset: QuerySet[Match],
        pagination: Any,
        request: HttpRequest,
        **params: Any,
    ) -> Any:
        player: Player = getattr(request, READ_PLAYER_ATTRIBUTE)
        viewer = _page_viewer(request)
        page = LimitOffsetPagination.paginate_queryset(
            self, queryset, pagination, request, **params
        )
        matches: list[Match] = list(page[self.items_attribute])
        changes = player_rating_changes(player, viewer, [match.pk for match in matches])
        page[self.items_attribute] = [
            player_match_out(match, viewer, changes.get(match.pk)) for match in matches
        ]
        return page


def player_match_out(
    match: Match, viewer: "_User", change: RatingHistory | None
) -> PlayerMatchOut:
    """``match`` as ``viewer`` sees it, with ``change``, the listed
    player's live update history row for it that ``viewer`` may see, or
    None."""
    return PlayerMatchOut(
        **dict(match_out(match, viewer)),
        rating_change=None if change is None else match_rating_change_out(change),
    )
