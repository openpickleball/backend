"""A Club's ranking of its members, on ``club_router`` (#886, ADR 0175),
mounted at /api/v1/clubs beside ``apps.clubs.club_api``'s router.

- ``GET /clubs/{code}/rankings`` (``list_club_rankings``): the members of a
  Club with an established rating, best first, for any signed-in Account.

The entries come from ``apps.ratings.rankings``, as ``list_rankings``'s do,
narrowed to the Club's visible members, so nobody is in a Club's ranking and
missing from its member list. The answer never says that a member was left
out. It shares the throttle of the member list and the Club's matches
(``apps.matches.club_api``, #887), since each gives names of players at the
Club.
"""

from django.conf import settings
from django.http import HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Query, Router
from ninja.decorators import decorate_view

from apps.clubs.club_api import ClubCode
from apps.clubs.visibility import clubs_readable_by
from apps.matches.api import request_account
from apps.players.club_api import club_members_throttle
from apps.public_ids.api import get_by_public_code
from apps.ratings.rankings import ranking_page
from apps.ratings.schemas import ClubRankingOut, ClubRankingQuery, club_ranking_out
from config.api_errors import ErrorResponse
from config.auth import account_auth
from config.throttling import account_throttle

club_router = Router(tags=["clubs"], auth=account_auth, throttle=account_throttle)


@club_router.get(
    "/{code}/rankings",
    response={200: ClubRankingOut, 404: ErrorResponse, 429: ErrorResponse},
    operation_id="list_club_rankings",
    throttle=club_members_throttle,
)
@decorate_view(never_cache)
def list_club_rankings(
    request: HttpRequest, code: ClubCode, query: Query[ClubRankingQuery]
) -> ClubRankingOut:
    """A Club's members by their rating in one official rating, best first.

    For any signed-in Account, with the same answer for everyone, a Club
    admin included. It lists the members whose `privacy.ranking_visibility`,
    `privacy.club_visibility`, and `privacy.search_visibility` are all
    `signed_in`, whose Account is active, and whose rating the engine labels
    established. So it holds only players who are in the Club's member list
    too, and no player aged 13 to 17. `privacy.area_ranking_visibility` does
    not matter here. A Club with nobody to list gets an empty `entries`.

    Only `singles` and `doubles` have rankings: `mixed_doubles`,
    `doubles_men`, and `doubles_women` get 422. The order is rating, then
    reliability, then OPEN Code. Exactly equal ratings share a `rank`, and
    ranks count only the players listed. There is no total count.

    Each entry says in `provisional` whether its rating holds live updates
    not yet replayed. The OPEN standard requires any app that shows an OPEN
    rating to show its reliability next to it. No OPEN rating is live yet, so
    every rating carries `demonstration: true` and can change.

    An unknown code gets 404, and so does a Club OPEN moderators took down,
    except for its own admins. This operation, the Club's member list
    (`GET /api/v1/clubs/{code}/members`), and its matches
    (`GET /api/v1/clubs/{code}/matches`) share one limit per Account, 30
    requests a minute and 300 a day together. Past that the answer is 429
    with a Retry-After header. Not stored by clients: the answer is sent with
    `Cache-Control: no-store`.
    """
    readable = clubs_readable_by(request_account(request))
    club = get_by_public_code(readable.only("pk"), code)
    page = ranking_page(
        query.rating_format,
        area=None,
        offset=query.offset,
        limit=query.page_size(),
        depth=settings.RANKING_DEPTH,
        # Only an area ranking has a minimum.
        minimum=0,
        club_id=club.pk,
    )
    return club_ranking_out(query, page)
