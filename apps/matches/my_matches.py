"""The signed-in player's own matches, with their rating change (#465, #500).

``list_my_matches`` (its items) and ``get_match`` return ``MyMatchOut``:
the ``MatchOut`` every match response shows, plus ``rating_change``, the
change the match made to the viewer's own rating as their rating history
stores it (``apps.ratings.match_changes``, ADR 0101). Each serves only
matches the viewer played in, and the change is always their own. A
player's match list carries the listed player's change instead
(``apps.matches.player_matches``, ADR 0156). No other match response
shows a rating change.

It lives apart from ``apps.matches.schemas`` because it imports
``apps.ratings``, whose schemas import that module.
"""

from typing import TYPE_CHECKING, Any, cast

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Field
from ninja.pagination import LimitOffsetPagination

from apps.matches.models import Match
from apps.matches.pagination import MatchHistoryPagination
from apps.matches.schemas import MatchOut, match_out
from apps.ratings.match_changes import viewer_rating_changes
from apps.ratings.models import RatingHistory
from apps.ratings.schemas import MatchRatingChangeOut, match_rating_change_out

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


class MyMatchOut(MatchOut):
    """A match you played in, with the change it made to your rating.

    ``rating_change`` is the change your rating history shows for this
    match, in singles or in overall doubles, with the rating's provisional
    label and the demonstration label. It is null when no change can be
    shown, which does not mean that your rating stayed the same: a match
    that left it the same has a delta of 0.
    """

    rating_change: MatchRatingChangeOut | None = Field(
        description=(
            "The change this match made to your rating: in singles for a "
            "singles match, and in overall doubles for every doubles match "
            "(plain, mixed, men's, or women's). It is the delta your rating "
            "history shows for this match's live update in that rating "
            "format, never worked out again. Null when the match does not "
            "count now (pending, disputed, voided, or on hold), and when no "
            "live update of your rating in that format names it: not applied "
            "yet, or rated only by a replay of the ledger, whose changes name "
            "no match. A doubles match whose live update changed your mixed, "
            "men's, or women's doubles category stat but names no change in "
            "overall doubles shows null too."
        )
    )


class MyMatchPagination(MatchHistoryPagination):
    """``MatchHistoryPagination`` whose items are ``MyMatchOut``.

    Each page's rating changes are read in one query
    (``viewer_rating_changes``), however many matches the page holds.
    """

    def paginate_queryset(
        self,
        queryset: QuerySet[Match],
        pagination: Any,
        request: HttpRequest,
        **params: Any,
    ) -> Any:
        page = LimitOffsetPagination.paginate_queryset(
            self, queryset, pagination, request, **params
        )
        viewer = cast("_User", request.auth)  # type: ignore[attr-defined]
        matches: list[Match] = list(page[self.items_attribute])
        changes = viewer_rating_changes(viewer, [match.pk for match in matches])
        page[self.items_attribute] = [
            my_match_out(match, viewer, changes.get(match.pk)) for match in matches
        ]
        return page


def my_match_out(
    match: Match, viewer: "_User", change: RatingHistory | None
) -> MyMatchOut:
    """``match`` as ``viewer`` sees it, with ``change``, the viewer's live
    update history row for it, or None."""
    return MyMatchOut(
        **dict(match_out(match, viewer)),
        rating_change=None if change is None else match_rating_change_out(change),
    )
