"""The signed-in player's own matches, with their rating change (#465, #500).

The items of ``list_my_matches`` are ``MyMatchOut``: the ``MatchOut`` every
match response shows, plus ``rating_change``, the change the match made to
the viewer's own rating in OPEN's newest calculation
(``apps.ratings.match_changes``, ADR 0101, ADR 0166). ``get_match`` returns
``MyMatchPageOut``, which adds ``rating_change_explanation``, why it did
(``apps.ratings.explanations``, #501). Each serves only matches the viewer
played in, and the change and its reason are always their own. A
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
from apps.ratings.explanations import OwnMatchChange
from apps.ratings.match_changes import MatchRatingChange, viewer_rating_changes
from apps.ratings.schemas import MatchRatingChangeOut, match_rating_change_out

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


class MyMatchOut(MatchOut):
    """A match you played in, with the change it made to your rating.

    ``rating_change`` is the change from OPEN's newest calculation of this
    match, in singles or in overall doubles, with its ``provisional`` field and
    ``demonstration: true``. It is null when no change can be shown, which does
    not mean that your rating stayed the same: a match that left your shown
    rating the same has a delta of 0, and a very small change can be 0 too.
    """

    rating_change: MatchRatingChangeOut | None = Field(
        description=(
            "The change this match made to your rating: in singles for a "
            "singles match, and in overall doubles for every doubles match "
            "(plain, mixed, men's, or women's), never your category stat. It "
            "is the delta from OPEN's newest calculation of the match, so it "
            "can move when OPEN recalculates ratings. The rating history keeps "
            "the delta from when the match was first rated, so the two can "
            "differ. 0 when the match left your shown rating the same: a very "
            "small change can be 0 too. Null when "
            "the match does not count now (pending, disputed, voided, or on "
            "hold), and when no change is stored for it: OPEN has not rated "
            "it yet, or did not count it. Null never means that your rating "
            "did not change."
        )
    )


class MyMatchPageOut(MyMatchOut):
    """One match you played in, with the change it made to your rating and
    a short explanation of that change."""

    rating_change_explanation: str | None = Field(
        description=(
            "Why this match moved your rating the way it did, in a few "
            "short sentences to show as they are: the share of the points "
            "your team won against the share OPEN expected from the ratings "
            "before the match. It is about the same calculation as "
            "rating_change, so the two always agree. It does not say why the "
            "change has its size, and names no other player. When OPEN can't "
            "explain the change, or has none to show, the text says so. Null "
            "exactly when the match does not count now (pending, disputed, "
            "voided, or on hold)."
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
    match: Match, viewer: "_User", change: MatchRatingChange | None
) -> MyMatchOut:
    """``match`` as ``viewer`` sees it, with ``change``, the change it made
    to the viewer's rating, or None."""
    return MyMatchOut(
        **dict(match_out(match, viewer)),
        rating_change=None if change is None else match_rating_change_out(change),
    )


def my_match_page_out(
    match: Match, viewer: "_User", own: OwnMatchChange
) -> MyMatchPageOut:
    """``match`` as ``viewer`` sees it, with ``own``, the change it made to
    their rating and why."""
    return MyMatchPageOut(
        **dict(my_match_out(match, viewer, own.change)),
        rating_change_explanation=own.explanation,
    )
