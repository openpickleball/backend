"""Joining Clubs, the player's own Clubs, and a Club's member list (#884,
ADR 0173), through ``apps.players.memberships``.

- ``PUT /clubs/{code}/membership`` (``join_club``): the signed-in Account's
  Player joins a Club. A repeat gets the same answer. 409 ``club_limit``
  past the limit.
- ``DELETE /clubs/{code}/membership`` (``leave_club``): 204 for every
  well-formed code, so a repeat is safe and the answer tells nothing.
- ``GET /me/clubs`` (``list_my_memberships``): the player's own Clubs. The
  player's AI assistant may read it too (#946, ADR 0192).
- ``GET /clubs/{code}/members`` (``list_club_members``): a Club's visible
  members, for any signed-in Account, with a search by name. It shares
  ``club_members_throttle`` with the Club's ranking (``list_club_rankings``,
  ``apps.ratings.club_api``, #886) and its matches (``list_club_matches``,
  ``apps.matches.club_api``, #887).

The answers never say that a member was left out. ``get_club``
(``apps.clubs.club_api``) has the member count, from the same rule.

``club_router`` is mounted at /api/v1/clubs beside ``apps.clubs.club_api``'s
router, and ``me_router`` at /api/v1/me/.
"""

import contextlib

from django.db.models.functions import Lower
from django.http import Http404, HttpRequest
from ninja import Field, Query, Router, Schema, Status

from apps.clubs.club_api import ClubCode
from apps.clubs.models import Club
from apps.clubs.schemas import club_picture_out
from apps.clubs.visibility import clubs_readable_by, shown_clubs
from apps.matches.api import request_account
from apps.matches.pagination import HISTORY_MAX_OFFSET
from apps.partners.assistant_auth import assistant_read_auth
from apps.partners.throttles import AppOrAssistantThrottle
from apps.players import memberships
from apps.players.api import (
    SEARCH_DAY_LIMIT,
    SEARCH_MAX_LENGTH,
    SEARCH_MAX_LIMIT,
    SEARCH_MIN_LENGTH,
    SEARCH_MINUTE_LIMIT,
    SearchText,
    name_match_q,
)
from apps.players.models import Player
from apps.players.ownership import NotOwnPlayer
from apps.players.schemas import ClubMemberOut, ClubMembersOut, MyClubOut
from apps.public_ids.api import get_by_public_code
from config.api_errors import ErrorResponse
from config.auth import account_auth
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import (
    DAY,
    MINUTE,
    FixedWindowThrottle,
    Windows,
    account_bucket,
    account_throttle,
)

club_router = Router(tags=["clubs"], auth=account_auth, throttle=account_throttle)
me_router = Router(tags=["clubs"], auth=account_auth, throttle=account_throttle)


class ClubMembersThrottle(FixedWindowThrottle):
    """Per-Account limits on who is in a Club: player search's fixed minute
    and day limits (ADR 0018), in counters of their own.

    The member list, its search, the Club's ranking, and its matches share
    them, since each gives names of players at the Club. Counted by the
    Account's primary key.
    """

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", SEARCH_MINUTE_LIMIT, MINUTE),
            ("day", SEARCH_DAY_LIMIT, DAY),
        )


# One instance for the three operations, so asking them in turn gains nothing.
club_members_throttle = ClubMembersThrottle("club_members")


class ClubMembersQuery(Schema):
    """The search text, and which page of members to return."""

    q: SearchText = Field(
        None,
        description=(
            "Only members with a word in their display name that starts with "
            f"this, {SEARCH_MIN_LENGTH} to {SEARCH_MAX_LENGTH} characters "
            "after leading and trailing spaces are removed, matched as in "
            "player search."
        ),
    )
    limit: int = Field(SEARCH_MAX_LIMIT, ge=1, le=SEARCH_MAX_LIMIT)
    offset: int = Field(0, ge=0, le=HISTORY_MAX_OFFSET)


def _own_player(request: HttpRequest) -> Player | None:
    """The Account's Player with what a membership change reads."""
    return (
        Player.objects.only("pk", "account_id", "home_club_id")
        .filter(account=request_account(request))
        .first()
    )


def _my_club_out(club: Club, home_club_id: int | None) -> MyClubOut:
    return MyClubOut(
        club=club.public_code,
        name=club.name,
        city=club.city,
        region=club.region,
        picture=club_picture_out(club),
        home_club=club.pk == home_club_id,
    )


@club_router.put(
    "/{code}/membership",
    response={
        200: MyClubOut,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="join_club",
    openapi_extra=conflict_responses(ConflictCode.CLUB_LIMIT),
)
def join_club(request: HttpRequest, code: ClubCode) -> MyClubOut:
    """Join a Club.

    Your own word that you belong to it: nobody approves it. It gives no
    right over any match and does not make you an admin of the Club. A player
    can be in at most 10 Clubs, 409 `club_limit` past that. Joining a Club
    you are in already changes nothing and gets the same answer. 404 for an
    unknown Club, one that OPEN moderators took down, and an Account with no
    player.

    Other players see you in the Club's member list only while your
    `privacy.club_visibility` and `privacy.search_visibility` are both
    `signed_in`. While `privacy.ranking_visibility` is `signed_in` too, they
    also see you in the Club's ranking once you have an established rating.
    The matches a Club lists do not depend on joining it (`list_club_matches`).
    """
    account = request_account(request)
    club = get_by_public_code(shown_clubs(), code)
    player = _own_player(request)
    if player is None:
        raise Http404
    try:
        memberships.join_club(player=player, actor=account, club=club)
    except memberships.ClubLimitReached as error:
        raise Conflict(ConflictCode.CLUB_LIMIT, str(error)) from None
    except (memberships.ClubNotShown, NotOwnPlayer):
        # Taken down, deleted, or deactivated meanwhile.
        raise Http404 from None
    return _my_club_out(club, player.home_club_id)


@club_router.delete(
    "/{code}/membership",
    response={204: None, 404: ErrorResponse},
    operation_id="leave_club",
)
def leave_club(request: HttpRequest, code: ClubCode) -> Status[None]:
    """Leave a Club.

    Always 204 for a well-formed OPEN Code, whether or not you were in the
    Club, so a repeat is safe. Leaving your home club clears it too. Works
    for a Club that OPEN moderators took down. 404 only for a malformed code.
    """
    player = _own_player(request)
    if player is not None:
        # Deactivated meanwhile: the same answer as no player.
        with contextlib.suppress(NotOwnPlayer):
            memberships.leave_club(
                player=player, actor=request_account(request), club_code=code
            )
    return Status(204, None)


@me_router.get(
    "/clubs",
    response={200: list[MyClubOut]},
    operation_id="list_my_memberships",
    auth=assistant_read_auth,
    throttle=AppOrAssistantThrottle(account_throttle),
)
def list_my_memberships(request: HttpRequest) -> list[MyClubOut]:
    """The Clubs you are in, your home club first, then by name.

    Only for you. Empty with no player. The Clubs you manage are in
    `list_my_clubs`.
    """
    player = _own_player(request)
    if player is None:
        return []
    return [
        _my_club_out(club, player.home_club_id)
        for club in memberships.own_clubs(player)
    ]


@club_router.get(
    "/{code}/members",
    response={
        200: ClubMembersOut,
        404: ErrorResponse,
        429: ErrorResponse,
    },
    operation_id="list_club_members",
    throttle=club_members_throttle,
)
def list_club_members(
    request: HttpRequest, code: ClubCode, query: Query[ClubMembersQuery]
) -> ClubMembersOut:
    """A Club's members: each one's OPEN Code and display name, by name and
    then OPEN Code.

    For any signed-in Account, with the same answer for everyone, a Club
    admin included. It lists the members whose `privacy.club_visibility` and
    `privacy.search_visibility` are both `signed_in` and whose Account is
    active, and `count` counts the same players. Every member said so
    themselves: OPEN does not check it.

    An unknown code gets 404, and so does a Club OPEN moderators took down,
    except for its own admins. Limited per Account to 30 requests a minute and
    300 a day, with or without `q`, counted together with requests for a
    Club's ranking (`GET /api/v1/clubs/{code}/rankings`) and its matches
    (`GET /api/v1/clubs/{code}/matches`); past that the answer is 429 with a
    Retry-After header.
    """
    readable = clubs_readable_by(request_account(request))
    club = get_by_public_code(readable.only("pk"), code)
    members = memberships.visible_members(club.pk)
    if query.q is not None:
        members = members.filter(name_match_q(query.q))
    page = members.only("public_code", "display_name").order_by(
        Lower("display_name"), "public_code"
    )[query.offset : query.offset + query.limit]
    return ClubMembersOut(
        items=[
            ClubMemberOut(code=member.public_code, display_name=member.display_name)
            for member in page
        ],
        count=members.count(),
    )
