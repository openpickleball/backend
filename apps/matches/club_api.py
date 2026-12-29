"""A Club's matches, on ``club_router`` (#887, ADR 0176; #905, ADR 0177),
mounted at /api/v1/clubs beside ``apps.clubs.club_api``'s router.

- ``GET /clubs/{code}/matches`` (``list_club_matches``): the matches that
  name a Club, and those that name none and have an Event the Club's list of
  Events shows, whose every player shows their Clubs and is 18 or older,
  newest first, for any signed-in Account.

``apps.matches.club_matches`` decides which matches. The answer is the same
for everyone, a player in the match and a Club admin included, and never
says that a match was left out. A row has its own schema, not ``MatchOut``:
that one names the Event's Organizer and holds what only the viewer may see.

It shares the member list's throttle, and a page names no more players than
a page of the member list, so it is no faster way to collect names.
"""

from datetime import date
from typing import Any, Final

from django.db.models import Prefetch, QuerySet
from django.http import HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Field, Router, Schema
from ninja.decorators import decorate_view
from ninja.pagination import LimitOffsetPagination, paginate

from apps.clubs.club_api import ClubCode
from apps.clubs.visibility import clubs_readable_by
from apps.matches.api import request_account
from apps.matches.club_matches import club_matches
from apps.matches.models import (
    BestOf,
    Game,
    GameTarget,
    Match,
    MatchFormat,
    MatchParticipant,
    ScoringType,
    Team,
    WinBy,
)
from apps.matches.pagination import HISTORY_MAX_OFFSET
from apps.matches.schemas import GameOut, ParticipantOut, player_out
from apps.matches.services import PLAYERS_PER_TEAM
from apps.players.api import SEARCH_MAX_LIMIT
from apps.players.club_api import club_members_throttle
from apps.public_ids.api import get_by_public_code
from config.api_errors import ErrorResponse
from config.auth import account_auth
from config.throttling import account_throttle

club_router = Router(tags=["clubs"], auth=account_auth, throttle=account_throttle)

# As many matches as name no more players than a page of the member list.
CLUB_MATCHES_PAGE_SIZE: Final = SEARCH_MAX_LIMIT // (
    len(Team) * max(PLAYERS_PER_TEAM.values())
)


# Never add the Event's Organizer or OPEN Code, who sent the match, or
# anything about the viewer (ADR 0176). The docstring is public: it is in the
# OpenAPI document.
class ClubMatchOut(Schema):
    """A match played at a Club, the same for everyone who may see it."""

    code: str
    format: MatchFormat
    played_on: date
    best_of: BestOf
    scoring_type: ScoringType
    game_target: GameTarget
    win_by: WinBy
    score_cap: int | None
    team_a: list[ParticipantOut]
    team_b: list[ParticipantOut]
    games: list[GameOut]
    event_name: str | None = Field(
        description="The name of the match's event, null for a match with none."
    )


def _with_club_match_details(matches: QuerySet[Match]) -> QuerySet[Match]:
    """Load what ``club_match_out`` reads and nothing else: no encrypted
    column, no Organizer, and no Account's address."""
    participants = (
        MatchParticipant.objects.select_related("player__account")
        .only(
            "match_id",
            "team",
            "player__public_code",
            "player__display_name",
            "player__account__is_active",
        )
        .order_by("pk")
    )
    return (
        matches.select_related("event")
        .only(
            "public_code",
            "format",
            "played_on",
            "best_of",
            "scoring_type",
            "game_target",
            "win_by",
            "score_cap",
            "event__name",
        )
        .prefetch_related(Prefetch("participants", queryset=participants))
        .prefetch_related(
            Prefetch("games", queryset=Game.objects.order_by("game_number"))
        )
    )


def club_match_out(match: Match) -> ClubMatchOut:
    """The row for ``match``, loaded through ``_with_club_match_details``."""
    teams: dict[str, list[ParticipantOut]] = {team: [] for team in Team.values}
    for participant in match.participants.all():
        # No viewer: a player sees their own match as everyone does.
        teams[participant.team].append(player_out(participant.player, None))
    return ClubMatchOut(
        code=match.public_code,
        format=MatchFormat(match.format),
        played_on=match.played_on,
        best_of=BestOf(match.best_of),
        scoring_type=ScoringType(match.scoring_type),
        game_target=GameTarget(match.game_target),
        win_by=WinBy(match.win_by),
        score_cap=match.score_cap,
        team_a=teams[Team.A],
        team_b=teams[Team.B],
        games=[
            GameOut(
                number=game.game_number,
                team_a=game.team_a_score,
                team_b=game.team_b_score,
            )
            for game in match.games.all()
        ],
        event_name=None if match.event is None else match.event.name,
    )


class ClubMatchPagination(LimitOffsetPagination):
    """Limit and offset paging of a Club's matches, as ``ClubMatchOut``."""

    class Input(Schema):
        limit: int = Field(CLUB_MATCHES_PAGE_SIZE, ge=1, le=CLUB_MATCHES_PAGE_SIZE)
        offset: int = Field(0, ge=0, le=HISTORY_MAX_OFFSET)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(max_limit=CLUB_MATCHES_PAGE_SIZE, **kwargs)

    def paginate_queryset(
        self,
        queryset: QuerySet[Match],
        pagination: Any,
        request: HttpRequest,
        **params: Any,
    ) -> Any:
        page = super().paginate_queryset(queryset, pagination, request, **params)
        page[self.items_attribute] = [
            club_match_out(match) for match in page[self.items_attribute]
        ]
        return page


@club_router.get(
    "/{code}/matches",
    response={200: list[ClubMatchOut], 404: ErrorResponse, 429: ErrorResponse},
    operation_id="list_club_matches",
    throttle=club_members_throttle,
)
@decorate_view(never_cache)
@paginate(ClubMatchPagination)
def list_club_matches(request: HttpRequest, code: ClubCode) -> QuerySet[Match]:
    """The matches played at a Club, newest first.

    For any signed-in Account, with the same answer for everyone, a Club
    admin and the match's own players included. It lists the confirmed
    matches that name the Club, and those that name no Club and were played
    in an event at this one. An event counts only while the Club's list of
    events (`GET /api/v1/clubs/{code}/events`) shows it: when the event
    leaves that list, its matches that do not name the Club leave this one.
    A match that names another Club is in that Club's list only, even when
    its event is at this Club.

    In every match listed, each player shows their Clubs
    (`privacy.club_visibility` is `signed_in`), has an active Account, and is
    18 or older today. One player who does not takes the whole match out. A
    match on hold as a possible repeat is left out too, and of a corrected
    match only the correction is listed.

    The players need not be members of the Club, and
    `privacy.search_visibility` does not matter here. `count` counts only the
    matches listed. A Club with nothing to list gets an empty page.

    A row has the event's name and nothing else about the event. The order is
    the date played, then the time OPEN recorded the match, both newest
    first.

    An unknown code gets 404, and so does a Club OPEN moderators took down,
    except for its own admins. This operation, the Club's member list
    (`GET /api/v1/clubs/{code}/members`), and its ranking
    (`GET /api/v1/clubs/{code}/rankings`) share one limit per Account, 30
    requests a minute and 300 a day together. Past that the answer is 429
    with a Retry-After header. Not stored by clients: the answer is sent with
    `Cache-Control: no-store`.
    """
    readable = clubs_readable_by(request_account(request))
    club = get_by_public_code(readable.only("pk"), code)
    matches = _with_club_match_details(club_matches(club.pk))
    return matches.order_by("-played_on", "-created_at", "-pk")
