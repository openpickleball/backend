"""Limit and offset paging of match lists and an Event's results files.

Shared by a player's match history (``apps/players/api.py``), the
matches awaiting the signed-in player's confirmation, the held matches
the signed-in Account may vouch for, and an Organizer's Event matches
(#566) and results files (#762) (all in ``apps/matches/api.py``). Each view
sets its own order. It lives here, not in either API module, because
``apps.players.api`` imports ``apps.matches.api``.
"""

from typing import TYPE_CHECKING, Any, cast

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Field, Schema
from ninja.pagination import LimitOffsetPagination

from apps.matches.models import Match, ResultsFile
from apps.matches.schemas import (
    HoldOut,
    event_match_out,
    match_out,
    results_file_summary_out,
)
from apps.matches.workflow import matches_vouched_at_own_level

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

HISTORY_PAGE_SIZE = 20
HISTORY_MAX_PAGE_SIZE = 100
# Postgres takes a bigint OFFSET: a larger one would fail in the database.
HISTORY_MAX_OFFSET = 2**63 - 1
# The request attribute that holds the Account a match history page is
# shown as, when the view sets one: a player's preview of their own match
# history (``apps.players.preview``) sets the stand-in Account it reads
# as. Otherwise the page is shown as the signed-in Account.
READ_VIEWER_ATTRIBUTE = "open_read_viewer"
# The request attribute that holds the Player whose match list a page is.
# ``apps.matches.player_matches`` needs it, to show that Player's rating
# changes, and has no fallback.
READ_PLAYER_ATTRIBUTE = "open_read_player"


def _page_viewer(request: HttpRequest) -> "_User":
    """The Account a page's matches are shown as."""
    viewer = getattr(request, READ_VIEWER_ATTRIBUTE, None)
    if viewer is not None:
        return cast("_User", viewer)
    # The signed-in Account, as ``apps.matches.api.request_account`` reads
    # it. Not imported from there, since that module imports this one.
    return cast("_User", request.auth)  # type: ignore[attr-defined]


class MatchHistoryPagination(LimitOffsetPagination):
    """Limit and offset paging of a match history, newest first.

    Each page's matches become ``MatchOut`` as the signed-in Account sees
    them (who is hidden depends on the viewer), or as the
    Account the view set in ``READ_VIEWER_ATTRIBUTE`` sees them.
    """

    class Input(Schema):
        limit: int = Field(HISTORY_PAGE_SIZE, ge=1, le=HISTORY_MAX_PAGE_SIZE)
        offset: int = Field(0, ge=0, le=HISTORY_MAX_OFFSET)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(max_limit=HISTORY_MAX_PAGE_SIZE, **kwargs)

    def paginate_queryset(
        self,
        queryset: QuerySet[Match],
        pagination: Any,
        request: HttpRequest,
        **params: Any,
    ) -> Any:
        page = super().paginate_queryset(queryset, pagination, request, **params)
        viewer = _page_viewer(request)
        page[self.items_attribute] = [
            match_out(match, viewer) for match in page[self.items_attribute]
        ]
        return page


class EventMatchPagination(MatchHistoryPagination):
    """``MatchHistoryPagination`` whose items are ``EventMatchOut``: an
    Event's matches, each with its Results File (#566). Load the queryset
    through ``with_event_match_details``."""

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
        viewer = _page_viewer(request)
        page[self.items_attribute] = [
            event_match_out(match, viewer) for match in page[self.items_attribute]
        ]
        return page


class ResultsFilePagination(MatchHistoryPagination):
    """``MatchHistoryPagination``'s limits for an Event's Results Files
    (#762), whose items are ``ResultsFileSummaryOut``. Load the queryset
    through ``with_results_file_counts``."""

    def paginate_queryset(
        self,
        queryset: QuerySet[Any],
        pagination: Any,
        request: HttpRequest,
        **params: Any,
    ) -> Any:
        page = LimitOffsetPagination.paginate_queryset(
            self, queryset, pagination, request, **params
        )
        viewer = _page_viewer(request)
        files: list[ResultsFile] = page[self.items_attribute]
        page[self.items_attribute] = [
            results_file_summary_out(results_file, viewer) for results_file in files
        ]
        return page


class HoldPagination(MatchHistoryPagination):
    """``MatchHistoryPagination`` whose items are ``HoldOut``.

    Each page's matches become a ``HoldOut``: the match as the signed-in
    Account sees it, and whether the Account's level has vouched for it.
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
        matches = list(page[self.items_attribute])
        # Once for the page, never once per match (#621).
        vouched = matches_vouched_at_own_level(matches, viewer)
        page[self.items_attribute] = [
            HoldOut(match=match_out(match, viewer), vouched=match.pk in vouched)
            for match in matches
        ]
        return page
