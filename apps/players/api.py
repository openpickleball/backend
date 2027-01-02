"""Player endpoints at /api/v1/players/ (issue #31).

A player's match history: the player's own Account sees every match they
played, in every status, unless it asks for a preview with ``view_as``
(below). Another signed-in, active Account sees only confirmed matches,
with no setting, players aged 13 to 17 included, and only while the
player's Account is active (``PlayerPrivacy.shown_to_signed_in``, ADR
0097). A player whose Account
is inactive gets the same 404 as an unknown or malformed code, so the
response never reveals that the player exists (ADR 0008). The status
filter is in the query, so the page's ``count`` never counts a match the
viewer may not see. Each match carries the change it made to the listed
player's rating, never the viewer's (issue #787, ADR 0156,
``apps.matches.player_matches``).

Player search (issue #191): a signed-in Account finds players to pick as
opponents or partners by the start of a word in their display name (the
name starts with ``q``, or a word after a space or a hyphen does), case
insensitive. It returns each player's OPEN Code and display name, and
never a player whose Account is inactive or whose ``search_visibility``
is private (issue #323: a player who left search, and every player aged
13 to 17 by default). ADR 0002 shows a Display Name to every signed-in
Account once Ratings are published; ADR 0018 allows this search before
then. Each result also carries the player's city and region (issue #383,
ADR 0018 as amended) while the player's ``city_region_visibility`` lets
the viewer (``PlayerPrivacy.visible_to``), and current Ratings
(``PlayerPrivacy.shown_to_signed_in``, ADR 0097), so a result never shows
more than the profile and the rating lookup would.
A search by name only needs at least three characters and lists at most
``SEARCH_MAX_LIMIT`` players; those and a per-Account throttle
(``SearchThrottle``) keep it from listing every player.

An AI assistant may call the match history, search, the profile, and the own
OPEN Code for its player, with an API token (issue #946, ADR 0192). It gets
the same answers, and its requests count apart.

A search may name a region, and a city in it, instead of or with ``q``
(issue #384, ADR 0018 as amended). It matches the stored text as the area
rankings do (ADR 0074), and only a player who is in search and shows their
city and region to signed-in players, the viewer's own Player included, so
no answer depends on a place someone hid. Only this search has pages, down
to ``SEARCH_DEPTH`` players, and it has a daily limit of its own. ninja checks
throttles after auth and before it parses the query, so a refused query
counts toward the limit and an unauthenticated request does not.

A player's profile (issue #124): any signed-in Account sees a player's
OPEN Code and display name, and their city and region while the
player's ``city_region_visibility`` lets the viewer. A player whose
Account is inactive gets the same 404 as an unknown or malformed code
(ADR 0008, ADR 0015). The profile shows the player's home club (issue #157)
while ``club_visibility`` lets the viewer and the Club is not taken down
(#888). The match history still names each match's Club, whatever that
setting says. It shows the gender division while
``gender_division_visibility`` lets the viewer, and the age in whole years
and the age group (``50+`` or none) while ``age_group_visibility`` does,
never before 18 (issues #404 and #563, ADR 0132); a Player whose birth year
and month or gender division were removed shows none of them.

The signed-in Account's own OPEN Code and profile address, and nothing
else, are at /api/v1/me/player-code (issue #946), for an AI assistant that
must not read the rest.

The signed-in Account's own Player is at /api/v1/me/player (``me_router``,
issue #124). Verifying the login address usually makes it from the
details stored at signup (ADR 0094). POST creates it, once per Account,
only for an Account whose own login address is verified, and answers 200
with the existing Player when there is one (only a sent ``home_club``
changes). The birth year and month, the gender division, the name,
the city and region, and the player's own estimated rating (#862) come from the stored details when the body sends no
profile field (``GET /api/v1/me/signup-details`` shows them), from the
body when it sends one, and, without stored details, from the details
the signup held in the session (ADR 0017, ADR 0019, ADR 0022,
``auth_session`` for either headless client), then the body. The first
and last name make the display name,
"First Last" for an adult and "First L." for a player aged 13 to 17 (ADR
0062). Read from the body, the first and last name, birth year and month,
and gender division are required, and the names get signup's checks.
An under-13 or future age refuses the session as signup does (issues
#220 and #225): the create sets the signup refusal flag, and every later
create in that session gets the same fixed 422, whatever its body. PATCH
refuses the birth year and month and the gender division: they are set
once, when the Player is created (ADR 0023). It refuses the display name
too: it is built from the names given at signup,
and the player chooses only ``privacy.name_format`` (ADR 0062).

The profile and the match history take ``view_as=signed_in``: with the
caller's own Player's code, each answers as it answers another signed-in
Account that played none of the matches, through the same code
(``apps.players.preview``, #440).
"""

import contextlib
import unicodedata
from typing import TYPE_CHECKING, Annotated, ClassVar

from django.conf import settings
from django.contrib.sessions.backends.base import SessionBase, UpdateError
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Case, IntegerField, Q, QuerySet, Value, When
from django.db.models.functions import Lower
from django.db.models.lookups import Exact
from django.http import Http404, HttpRequest, HttpResponse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from ninja import Field, File, Query, Router, Schema, Status, UploadedFile
from ninja.decorators import decorate_view
from ninja.errors import HttpError
from ninja.errors import ValidationError as NinjaValidationError
from ninja.pagination import paginate
from ninja.params.functions import Query as QueryParam
from pydantic import BeforeValidator, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError

from apps.accounts.addresses import has_verified_login_address
from apps.accounts.forms import PlayerNamesForm
from apps.clubs.models import Club
from apps.clubs.visibility import shown_clubs
from apps.matches.api import request_account
from apps.matches.models import Match, MatchStatus, RatingFormat
from apps.matches.pagination import (
    READ_PLAYER_ATTRIBUTE,
    READ_VIEWER_ATTRIBUTE,
)
from apps.matches.player_matches import PlayerMatchOut, PlayerMatchPagination
from apps.matches.schemas import with_match_details
from apps.partners.assistant_auth import assistant_read_auth
from apps.partners.throttles import AppOrAssistantThrottle
from apps.players import pictures
from apps.players.estimate import format_estimated_rating
from apps.players.models import (
    BIRTH_FIELDS,
    FUTURE_BIRTH_MONTH_MESSAGE,
    UNDER_MINIMUM_AGE_MESSAGE,
    PictureReportReason,
    Player,
    Visibility,
)
from apps.players.picture_api import (
    WEBP_RESPONSE,
    PictureSize,
    picture_response,
    upload_errors,
)
from apps.players.picture_reports import ReportExists, ReportRefused, report_picture
from apps.players.preview import VIEW_AS_DESCRIPTION, ViewAs, read_viewer
from apps.players.schemas import (
    MyPlayerCodeOut,
    MyPlayerOut,
    PictureReportIn,
    PictureReportOut,
    PlayerCreateIn,
    PlayerProfileOut,
    PlayerUpdateIn,
    SignupDetailsOut,
    my_player_out,
    player_profile_out,
)
from apps.players.services import (
    UNKNOWN_CLUB_MESSAGE,
    NotOwnPlayer,
    create_player,
    update_privacy,
    update_profile,
)
from apps.players.signup import (
    NewProfile,
    delete_signup_hold,
    drop_signup_details,
    has_signup_hold,
    is_signup_refused,
    peek_signup_details,
    profile_from_details,
    readable_signup_details,
    refuse_signup,
)
from apps.public_ids.api import PublicCodePath, get_by_public_code
from apps.public_ids.codes import CodeType, normalize
from apps.ratings.models import RatingState
from apps.ratings.rankings import Area
from apps.ratings.schemas import AreaText, RatingOut, rating_out
from apps.ratings.stats import SHARED_KEYS
from config.api_errors import ErrorResponse, model_validation_error
from config.auth import account_auth, auth_session
from config.conflicts import Conflict, ConflictCode, conflict_responses
from config.throttling import (
    DAY,
    MINUTE,
    FixedWindowThrottle,
    Windows,
    account_bucket,
    account_throttle,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

router = Router(tags=["players"], auth=account_auth, throttle=account_throttle)
# The signed-in Account's own Player, mounted at /api/v1/me/.
me_router = Router(tags=["players"], auth=account_auth, throttle=account_throttle)

PlayerCode = Annotated[str, PublicCodePath(CodeType.PLAYER)]
# A player read's preview option (``apps.players.preview``).
_VIEW_AS_QUERY = QueryParam(None, description=VIEW_AS_DESCRIPTION)

SEARCH_MIN_LENGTH = 3
SEARCH_MAX_LENGTH = 64
SEARCH_DEFAULT_LIMIT = 10
SEARCH_MAX_LIMIT = 20
SEARCH_MINUTE_LIMIT = 30
SEARCH_DAY_LIMIT = 300
SEARCH_PLACE_DAY_LIMIT = 100
# The most players a search with a region reaches, over all its pages.
SEARCH_DEPTH = 200
# Fixed text, never a submitted value.
EMAIL_NOT_VERIFIED_MESSAGE = "Verify your email address before creating your player."
# One answer for no stored details and an unverified login address
# (#476, ADR 0094).
SIGNUP_DETAILS_NOT_FOUND_MESSAGE = "No signup details are waiting for this account."
# The create body's fields that replace the stored signup details.
_PROFILE_FIELDS = (
    "first_name",
    "last_name",
    "birth_year",
    "birth_month",
    "gender_division",
    "city",
    "region",
    "estimated_rating",
)
_MISSING_DETAIL_MESSAGES = {
    "first_name": "Enter your first name.",
    "last_name": "Enter your last name.",
    "birth_year": "Enter your birth year.",
    "birth_month": "Enter your birth month.",
    "gender_division": "Choose a gender.",
}
# Control characters and lone surrogates. Postgres refuses a NUL in a
# query parameter, which would be a 500.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs"})


@router.get(
    "/{code}/matches",
    response={200: list[PlayerMatchOut], 404: ErrorResponse},
    operation_id="list_player_matches",
    auth=assistant_read_auth,
    throttle=AppOrAssistantThrottle(account_throttle),
)
@paginate(PlayerMatchPagination)
def list_player_matches(
    request: HttpRequest, code: PlayerCode, view_as: ViewAs | None = _VIEW_AS_QUERY
) -> QuerySet[Match]:
    """The matches a player played, newest first.

    The player sees every status. Anyone else signed in sees confirmed
    matches only, and gets 404, as for an unknown code, when the player's
    Account is inactive. With ``view_as=signed_in``, the player sees their
    own list as another signed-in player sees it.

    Each match's rating_change is the change it made to the rating of the
    player whose list this is, not to yours: in their singles rating for a
    singles match, and in their overall doubles rating for every doubles
    match. The player gets the change from OPEN's newest calculation of the
    match, so a replay of the ledger can move it. Anyone else, and
    ``view_as``, gets the change their rating history kept from when a live
    update first rated the match, which a replay does not move. So the two
    can see different numbers for one match. A change of 0 is sent as 0. Null
    never means that: it means no change can be shown. It is null while the
    match does not count (pending, disputed, voided, or on hold), and while
    no change is stored for it: OPEN has not rated it yet, or did not count it. For anyone but the player, it is also
    null when only a replay rated the match, when the rating before it is from
    another parameter set, and while another player in the match has an
    inactive Account. No OPEN rating is live yet, so each change
    carries ``demonstration: true`` and is not final.
    """
    viewer = read_viewer(request_account(request), code, view_as)
    # The page's matches are shown as this viewer too.
    setattr(request, READ_VIEWER_ATTRIBUTE, viewer)
    player = get_by_public_code(
        Player.objects.select_related("account", "privacy"), code
    )
    # Whose rating changes the page's matches carry.
    setattr(request, READ_PLAYER_ATTRIBUTE, player)
    matches = Match.objects.filter(participants__player=player)
    if viewer.pk != player.account_id:
        if not player.privacy.shown_to_signed_in(viewer):
            raise Http404
        matches = matches.filter(status=MatchStatus.CONFIRMED)
    return with_match_details(matches, viewer).order_by(
        "-played_on", "-created_at", "-pk"
    )


class SearchThrottle(FixedWindowThrottle):
    """Per-Account limits on player search: a minute window and a day window,
    and a second day window for searches with a region (issue #384).

    Fixed limits, not settings (ADR 0018). Counted as every API throttle
    is (``config.throttling.FixedWindowThrottle``): one counter per scope,
    window, and Account primary key, with ``cache.add`` then
    ``cache.incr``, so requests from one Account on several workers never
    lose a count. The key never holds ``str(request.auth)``, which is the
    Account's email.

    The minute window is checked first, and the day counter grows only
    when the minute window allows the request, so a burst the minute limit
    refuses does not use up the day. Fixed windows allow a burst across a
    window edge (about 60 searches within seconds across a minute edge,
    about 600 across the UTC day edge). Accepted.

    A request with ``region`` in its query string, whatever its value, also
    counts in the ``place_day`` window, checked between the other two: a
    search it refuses does not use up the day, and once it is full a search
    by name alone still works. It is read before the query is validated, so
    a refused region counts.

    Search's operation passes this throttle itself, which replaces the
    router's per-Account throttle, so a search never counts against the
    Account's budget for other operations. An AI assistant's searches have a
    second instance, with counters of their own (#946, ADR 0192), so an
    assistant never uses up the player's searches in the app.
    """

    windows: ClassVar[Windows] = (
        ("minute", SEARCH_MINUTE_LIMIT, MINUTE),
        ("day", SEARCH_DAY_LIMIT, DAY),
    )
    place_windows: ClassVar[Windows] = (
        ("minute", SEARCH_MINUTE_LIMIT, MINUTE),
        ("place_day", SEARCH_PLACE_DAY_LIMIT, DAY),
        ("day", SEARCH_DAY_LIMIT, DAY),
    )

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return self.windows

    def limits_for(self, request: HttpRequest) -> Windows:
        return self.place_windows if "region" in request.GET else self.limits()


def _search_text(value: object) -> object:
    """Strip a search query and check it, with fixed messages only.

    The messages never repeat the value, since a 422 returns them to the
    client. None is no search text: ``PlayerSearchQuery`` says when it is
    needed.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise PydanticCustomError("string_type", "Enter the search text.")
    text = value.strip()
    if any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in text):
        raise PydanticCustomError(
            "invalid_characters", "The search text has a character not allowed."
        )
    if len(text) < SEARCH_MIN_LENGTH:
        raise PydanticCustomError(
            "too_short",
            f"Enter at least {SEARCH_MIN_LENGTH} characters to search.",
        )
    if len(text) > SEARCH_MAX_LENGTH:
        raise PydanticCustomError(
            "too_long",
            f"Enter at most {SEARCH_MAX_LENGTH} characters to search.",
        )
    return text


SearchText = Annotated[
    str | None,
    BeforeValidator(_search_text),
    Field(
        json_schema_extra={
            "minLength": SEARCH_MIN_LENGTH,
            "maxLength": SEARCH_MAX_LENGTH,
        }
    ),
]


def _no_region(info: ValidationInfo) -> bool:
    """True when no region was sent, False when one was, refused or not.

    A refused region is not in ``info.data``. It has its own error, so the
    checks that call this add no second one about a missing region.
    """
    return "region" in info.data and info.data["region"] is None


class PlayerSearchQuery(Schema):
    """The search text, the place, and which page of players to return."""

    # The region comes first, so the checks on the later fields can read it.
    region: AreaText = Field(
        None,
        description=(
            "Only players whose region is this, ignoring case and spaces at "
            "each end, and who show their city and region to signed-in "
            "players. With it, q is optional and the answer has pages."
        ),
    )
    city: AreaText = Field(
        None,
        description=(
            "Only players whose city is this too, matched like the region. "
            "Needs region."
        ),
    )
    q: SearchText = Field(
        None,
        validate_default=True,
        description=(
            "The start of a word in the display name, "
            f"{SEARCH_MIN_LENGTH} to {SEARCH_MAX_LENGTH} characters "
            "after leading and trailing spaces are removed. Required without "
            "region. With region, both must match."
        ),
    )
    limit: int = Field(SEARCH_DEFAULT_LIMIT, ge=1, le=SEARCH_MAX_LIMIT)
    offset: int = Field(
        0,
        ge=0,
        description=(
            "How many players to skip. Over 0 it needs region. No search "
            f"reaches more than {SEARCH_DEPTH} players: an offset of "
            f"{SEARCH_DEPTH} or more is refused, and a page that would pass "
            f"player {SEARCH_DEPTH} is cut short there."
        ),
    )

    @field_validator("city")
    @classmethod
    def _city_needs_region(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and _no_region(info):
            raise PydanticCustomError("region_required", "Give a region with the city.")
        return value

    @field_validator("q")
    @classmethod
    def _q_or_region(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None and _no_region(info):
            # The type and message of pydantic's own missing field.
            raise PydanticCustomError("missing", "Field required")
        return value

    @field_validator("offset")
    @classmethod
    def _within_depth(cls, value: int, info: ValidationInfo) -> int:
        if value and _no_region(info):
            raise PydanticCustomError(
                "region_required", "Give a region to skip players."
            )
        if value >= SEARCH_DEPTH:
            raise PydanticCustomError(
                "too_deep", "offset passes the last player a search reaches."
            )
        return value

    def area(self) -> Area | None:
        """The place to search in, or None for a search by name alone."""
        if self.region is None:
            return None
        return Area(region=self.region, city=self.city)


class PlayerSearchResult(Schema):
    """One player found, with what a result row shows.

    The city and region follow the player's own setting for them, as on
    the profile. The current singles and doubles Ratings are shown as the
    rating lookup shows them.
    """

    code: str
    display_name: str
    city: str | None = Field(
        description=(
            "Null when the player's city and region setting hides it from "
            "you, or when the player gave none."
        )
    )
    region: str | None = Field(
        description=(
            "Null when the player's city and region setting hides it from "
            "you, or when the player gave none."
        )
    )
    ratings: dict[RatingFormat, RatingOut] = Field(
        description=(
            "The player's current singles and doubles ratings keyed by "
            "rating format, as the rating lookup gives them without the "
            "lookup's percentile, each with its "
            "reliability. Your own result also has your mixed, men's, and "
            "women's doubles category stats, which are not official OPEN "
            "ratings (official is false). Empty when the player has none."
        )
    )


class PlayerSearchOut(Schema):
    """The players found, best match first. No total count."""

    items: list[PlayerSearchResult]
    has_more: bool | None = Field(
        description=(
            "Whether more players follow this page, within the "
            f"{SEARCH_DEPTH} a search reaches. Null for a search with no "
            "region, which has no pages."
        )
    )


def name_match_q(text: str) -> Q:
    """Players whose display name, or a word in it after a space or a hyphen,
    starts with ``text``, case insensitive. Django escapes LIKE wildcards, so
    ``%``, ``_``, and ``\\`` match literally. For player search and a Club's
    member list (#884)."""
    return (
        Q(display_name__istartswith=text)
        | Q(display_name__icontains=f" {text}")
        | Q(display_name__icontains=f"-{text}")
    )


def find_players(
    text: str | None, area: Area | None, *, offset: int, limit: int
) -> tuple[list[Player], bool | None]:
    """The players a search lists, and whether more follow them.

    Only players whose Account is active and whose ``search_visibility`` is
    ``SIGNED_IN`` (issue #323), so a player who left search, every player
    aged 13 to 17 by default, and a Player with no privacy row never appear,
    to any viewer.

    With ``text``, players whose name matches it (``name_match_q``). With ``area``, players whose region (and city)
    equals it, ignoring case, as ``ranking_candidates`` matches it (ADR
    0074), whose ``city_region_visibility`` is ``SIGNED_IN``, and who have a
    birth year and month (``isnull``, which decrypts nothing). The viewer's
    own Player gets no exception, so a hidden place never decides an answer.

    Names that start with ``text`` come first, then by name (case
    insensitive), then by OPEN Code, so the order is total and pages never
    overlap. Without an area there are no pages, and whether more follow is
    None. With an area, a page that would pass ``SEARCH_DEPTH`` is cut short
    there, with nothing more to follow, so ``has_more`` never points at a
    page the API refuses. The caller checks that ``offset`` is under it. One
    query.
    """
    players = Player.objects.filter(
        account__is_active=True, privacy__search_visibility=Visibility.SIGNED_IN
    )
    order: list[str | Lower] = [Lower("display_name"), "public_code"]
    if text is not None:
        players = players.filter(name_match_q(text)).annotate(
            later_word=Case(
                When(display_name__istartswith=text, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        order.insert(0, "later_word")
    end = offset + limit
    if area is not None:
        players = players.filter(
            Exact(Lower("region"), Lower(Value(area.region))),
            privacy__city_region_visibility=Visibility.SIGNED_IN,
            birth_year__isnull=False,
            birth_month__isnull=False,
        )
        if area.city is not None:
            players = players.filter(Exact(Lower("city"), Lower(Value(area.city))))
        # One more than asked, to tell whether more exist within the depth.
        end = min(end + 1, SEARCH_DEPTH)
    rows = list(
        players.order_by(*order)
        # The account and privacy columns ``PlayerPrivacy.visible_to`` and
        # ``shown_to_signed_in`` read, and no encrypted field.
        .select_related("account", "privacy")
        .only(
            "public_code",
            "display_name",
            "city",
            "region",
            "account__id",
            "account__is_active",
            "privacy__player",
            "privacy__city_region_visibility",
        )[offset:end]
    )
    return rows[:limit], None if area is None else len(rows) > limit


def _search_result(
    player: Player, viewer: "_User", states: list[RatingState]
) -> PlayerSearchResult:
    """``player`` as ``viewer`` may see it in search.

    The city and region as ``player_profile_out`` shows them, through
    ``PlayerPrivacy.visible_to``, and the ratings as ``get_player_ratings``
    shows them, through ``PlayerPrivacy.shown_to_signed_in``. ``states``
    holds the player's states only when their ratings are shown to the
    viewer.
    """
    privacy = player.privacy
    shown = privacy.visible_to("city_region_visibility", viewer)
    own = viewer.pk == player.account_id
    return PlayerSearchResult(
        code=player.public_code,
        display_name=player.display_name,
        city=(player.city or None) if shown else None,
        region=(player.region or None) if shown else None,
        ratings={
            RatingFormat(state.rating_format): rating_out(state, own=own)
            for state in states
        },
    )


def _shown_ratings(
    players: list[Player], viewer: "_User"
) -> dict[int, list[RatingState]]:
    """The current ratings of each player whose ratings ``viewer`` may see.

    Another player's ``singles`` and ``doubles`` ratings only
    (``SHARED_KEYS``): a doubles category names the player's gender
    division (ADR 0024), and search lists players by name, so a category
    stat here would list divisions in bulk, which nothing does: no ranking
    lists a doubles category (ADR 0103). The viewer's own Player shows every
    format, as the rating
    lookup does. At most one query for the whole page (none when no rating
    is shown), keyed by the Player's row id, each list in rating format
    order.
    """
    own = [player.pk for player in players if player.account_id == viewer.pk]
    others = [
        player.pk
        for player in players
        if player.account_id != viewer.pk and player.privacy.shown_to_signed_in(viewer)
    ]
    states: dict[int, list[RatingState]] = {pk: [] for pk in own + others}
    if states:
        rows = RatingState.objects.filter(
            Q(player_id__in=own)
            | Q(player_id__in=others, rating_format__in=SHARED_KEYS)
        ).order_by("player_id", "rating_format")
        for state in rows:
            states[state.player_id].append(state)
    return states


@router.get(
    "/search",
    response={200: PlayerSearchOut, 429: ErrorResponse},
    operation_id="search_players",
    auth=assistant_read_auth,
    throttle=AppOrAssistantThrottle(
        SearchThrottle("player_search"),
        assistant_extra=SearchThrottle("assistant_search"),
    ),
)
def search_players(
    request: HttpRequest, query: Query[PlayerSearchQuery]
) -> PlayerSearchOut:
    """Find players by the start of a word in their display name, by region
    and city, or by both.

    For picking an opponent or partner. Players whose Account is inactive
    never appear, nor does a player whose privacy.search_visibility is
    private, to anyone, the player included. Every player aged 13 to 17
    starts private. A player left out can still be named in a match by
    OPEN Code. Limited per Account to 30 searches a minute and 300 a
    day, and 100 a day with a region; past that the answer is 429 with a
    Retry-After header.

    With region, and city if you like, q is optional. Both match the whole
    region or city the player entered, ignoring case, so another spelling is
    another place. Only players whose privacy.city_region_visibility is
    signed_in can match, your own player included: a player who hides their
    city and region is left out, with q too. Only a search with a region has
    pages: use limit and offset, down to 200 players, while has_more is true.

    Each result carries the player's city and region only while the player's
    own setting shows them to you, exactly as their profile does, and their
    current singles and doubles ratings, exactly as the rating lookup does
    without the lookup's percentile (your own result also has your doubles
    category stats). A player who joined at 13 to 17 shows no city or
    region, at 18 too, until they change that setting. Each rating comes
    with its reliability: the OPEN standard requires any app that shows an
    OPEN rating to show its reliability next to it. While no OPEN rating is
    live, label it "Pilot rating". Do not show players the word "provisional":
    for a rating that is not established, the reliability level already says
    so. Confirmed self-reported matches count, but less than matches from an
    organized event. Reliability for a player with only self-reported matches
    stays below 60, however many they play: 60 or more needs at least 3 matches
    from a tournament, a league, or verified rec play in the same rating
    format. A value stored before this rule started can show more. No OPEN
    rating is live yet, so every rating carries ``demonstration: true`` and can
    change.
    """
    viewer = request_account(request)
    players, has_more = find_players(
        query.q, query.area(), offset=query.offset, limit=query.limit
    )
    states = _shown_ratings(players, viewer)
    return PlayerSearchOut(
        items=[
            _search_result(player, viewer, states.get(player.pk, []))
            for player in players
        ],
        has_more=has_more,
    )


# Registered after "/search", so that path never reaches this one.
@router.get(
    "/{code}",
    response={200: PlayerProfileOut, 404: ErrorResponse},
    operation_id="get_player",
    auth=assistant_read_auth,
    throttle=AppOrAssistantThrottle(account_throttle),
)
def get_player(
    request: HttpRequest, code: PlayerCode, view_as: ViewAs | None = _VIEW_AS_QUERY
) -> PlayerProfileOut:
    """A player's OPEN Code and display name, and their city and region,
    home club, gender division, age, and age group when the player's
    privacy settings let the viewer see them. The age and the age group
    are never shown before 18, not even to the player.

    A player whose Account is inactive gets the same 404 as an unknown or
    malformed code. With ``view_as=signed_in``, the player sees their own
    profile as another signed-in player sees it.
    """
    viewer = read_viewer(request_account(request), code, view_as)
    player = get_by_public_code(
        Player.objects.select_related("account", "privacy", "home_club"), code
    )
    if not player.account.is_active:
        raise Http404
    return player_profile_out(player, viewer)


def _home_club(code: str | None) -> Club | None:
    """The Club ``code`` names, None for null, or a fixed 422.

    An unknown, a taken-down (#888), and a malformed code get the same 422 on
    ``body.home_club``, never the code (CLAUDE.md, API).
    """
    if code is None:
        return None
    canonical = normalize(code, CodeType.CLUB)
    club = (
        shown_clubs().filter(public_code=canonical).first()
        if canonical is not None
        else None
    )
    if club is None:
        raise NinjaValidationError(
            [
                {
                    "loc": ("body", "home_club"),
                    "type": "invalid",
                    "msg": UNKNOWN_CLUB_MESSAGE,
                }
            ]
        )
    return club


def _has_player(account: "_User") -> bool:
    return Player.objects.filter(account=account).exists()


def _is_duplicate_player(error: DjangoValidationError) -> bool:
    """Whether ``create_player`` refused a second Player for the Account."""
    found = getattr(error, "error_dict", {}).get("account", [])
    return any(item.code == "unique" for item in found)


class _BodyNameError(Exception):
    """The body's names failed signup's checks: ``validation_error`` is the
    422 to raise unless the age refuses the session first."""

    def __init__(self, validation_error: NinjaValidationError) -> None:
        super().__init__("The body's names were refused.")
        self.validation_error = validation_error


def _is_refused_birth(year: int | None, month: int | None) -> bool:
    """Whether ``create_player`` would refuse this age as under 13 or future."""
    candidate = Player(birth_year=year, birth_month=month)
    try:
        candidate._clean_rules(BIRTH_FIELDS)
    except DjangoValidationError as error:
        return _is_refused_age(error)
    return False


def _body_names(payload: PlayerCreateIn) -> tuple[str, str]:
    """The body's first and last name after signup's checks, or a 422.

    ``PlayerNamesForm`` applies the signup rules (ADR 0022), with its fixed
    messages on ``body.first_name`` and ``body.last_name``.
    """
    form = PlayerNamesForm(
        data={"first_name": payload.first_name, "last_name": payload.last_name}
    )
    if not form.is_valid():
        raise _BodyNameError(
            NinjaValidationError(
                [
                    {
                        "loc": ("body", name),
                        "type": error.code or "invalid",
                        "msg": message,
                    }
                    for name, errors in form.errors.as_data().items()
                    for error in errors
                    for message in error.messages
                ]
            )
        )
    return form.cleaned_data["first_name"], form.cleaned_data["last_name"]


def _profile_from_body(payload: PlayerCreateIn) -> NewProfile:
    """``create_player``'s values from the body, when nothing is held.

    A 422 names each required value missing (left out or null), then each
    name signup's checks refuse. ``create_player`` checks the values.
    """
    missing = [
        {"loc": ("body", name), "type": "missing", "msg": message}
        for name, message in _MISSING_DETAIL_MESSAGES.items()
        if getattr(payload, name) is None
    ]
    year, month = payload.birth_year, payload.birth_month
    division = payload.gender_division
    if missing or year is None or month is None or division is None:
        raise NinjaValidationError(missing)
    first, last = _body_names(payload)
    return {
        "first_name": first,
        "last_name": last,
        "birth_year": year,
        "birth_month": month,
        "gender_division": division,
        "city": payload.city,
        "region": payload.region,
        "estimated_rating": payload.estimated_rating,
        # ``create_player`` gives an estimate the time of the create.
        "estimated_rating_given_at": None,
    }


def _save_token_session(request: HttpRequest, session: SessionBase) -> None:
    """Save the app client's token session after a change.

    The browser client's session is saved by Django's middleware. The app
    client's token session is saved here: ``save()`` keeps its key, so the
    token still works. When a concurrent logout already deleted that
    session, ``save()`` raises ``UpdateError``; the session is gone, so
    there is nothing left to change.
    """
    if session is request.session:
        return
    with contextlib.suppress(UpdateError):
        session.save()


def _take_hold(request: HttpRequest, session: SessionBase, account: "_User") -> None:
    """Remove the signup details kept for ``account``: its stored row
    (#476, ADR 0094) and its hold in ``session``.

    A hold the create could not use (the old shape, ADR 0070, or
    malformed) is removed too, so no plain-text value outlives the Player.
    """
    delete_signup_hold(account)
    if drop_signup_details(session, account):
        _save_token_session(request, session)


# The age refusals that refuse the session, as signup does: under 13, and
# a future birth year and month (issue #225).
_REFUSED_AGE_MESSAGES = (UNDER_MINIMUM_AGE_MESSAGE, FUTURE_BIRTH_MONTH_MESSAGE)


def _is_refused_age(error: DjangoValidationError) -> bool:
    """Whether ``create_player`` refused the age as under 13 or future."""
    found = getattr(error, "error_dict", {}).get("birth_month", [])
    return any(
        message in item.messages for item in found for message in _REFUSED_AGE_MESSAGES
    )


def _refuse(request: HttpRequest, session: SessionBase) -> NinjaValidationError:
    """Refuse the session for age, and the fixed 422 to raise.

    The same answer for the first create refused for age and every later
    one in the session, so nothing in it depends on the body (issues #220
    and #225).
    """
    refuse_signup(session)
    _save_token_session(request, session)
    return NinjaValidationError(
        [
            {
                "loc": ("body", "birth_month"),
                "type": "invalid",
                "msg": UNDER_MINIMUM_AGE_MESSAGE,
            }
        ]
    )


@me_router.post(
    "/player",
    response={
        200: MyPlayerOut,
        201: MyPlayerOut,
        403: ErrorResponse,
        404: ErrorResponse,
    },
    operation_id="create_my_player",
)
def create_my_player(
    request: HttpRequest, payload: PlayerCreateIn | None = None
) -> Status[MyPlayerOut]:
    """Create the signed-in Account's Player, or return the one it has.

    The Account's own email address must be verified (403 otherwise). 201
    with the new Player. An Account has one Player: when it already has
    one, the answer is 200 with that Player, and only ``home_club``, when
    sent, changes, as PATCH changes it (a bad code is PATCH's 422, and an
    Account deactivated meanwhile gets 404); every other value in the body
    is never applied, though the body still gets the schema's checks
    first, so a malformed field is a 422 (ADR 0094). Verifying the login address usually makes the
    Player already. Otherwise the values come from the details stored at
    signup (``GET /api/v1/me/signup-details``) when the body sends no
    profile field (``{}``, or no body at all), which confirms them, the
    player's own estimated rating included; a body with profile fields
    replaces them. ``estimated_rating`` counts as a profile field, so
    sending it alone while stored details wait is read as replacing them:
    the missing ones get a 422, and the stored ones stay. Null, or an empty text for the estimate,
    counts as not sent. Without stored details, they come from the details
    held at signup in this session, then the body (ADR 0017, ADR 0019,
    ADR 0022). Read from the body, the first and last name, birth year
    and month, and gender division are required, the names with signup's
    checks. ``home_club``, an optional Club OPEN Code, is read from the
    body either way. The display name
    is built from the names: "First Last" for an adult, "First L." for a
    player aged 13 to 17 (ADR 0062). The stored and held details are
    removed once the Player exists (on a 200 too), so a create refused
    for any other reason can be retried. A player under 13, or a birth
    year and month in the future, is refused with a fixed 422, and the
    refusal holds for the session, as at signup: every later create in it
    gets the same 422, and so does a signup after logout (ADR 0017).
    """
    # No body at all is the same as ``{}``: it confirms stored details.
    payload = payload or PlayerCreateIn(home_club=None, estimated_rating=None)
    account = request_account(request)
    if not has_verified_login_address(account):
        raise HttpError(403, EMAIL_NOT_VERIFIED_MESSAGE)
    session = auth_session(request)
    if _has_player(account):
        # The hold lives only until the Player exists (ADR 0017).
        _take_hold(request, session, account)
        return _existing_player(account, payload)
    if is_signup_refused(session):
        # Never reads the body's age: the answer depends on nothing sent.
        raise _refuse(request, session)
    # The stored row first (#476, ADR 0094): an empty body (no profile
    # field) confirms it, a body with profile fields replaces it. Without
    # a row, the session hold of a signup from before it, then the body.
    # An undecryptable row counts as absent; it is still deleted once the
    # Player exists.
    if _sends_profile(payload) and has_signup_hold(account):
        held = None
    else:
        held = readable_signup_details(account) or peek_signup_details(session, account)
    if held:
        profile = profile_from_details(held)
    else:
        try:
            profile = _profile_from_body(payload)
        except _BodyNameError as error:
            # An age refusal wins over a name error, as in create_player:
            # the first refused create hides every other error.
            if _is_refused_birth(payload.birth_year, payload.birth_month):
                raise _refuse(request, session) from None
            raise error.validation_error from None
    try:
        # Not a signup detail: read from the body either way (issue #157).
        home_club = _home_club(payload.home_club)
    except NinjaValidationError:
        # An age refusal wins over this error too.
        if _is_refused_birth(profile["birth_year"], profile["birth_month"]):
            raise _refuse(request, session) from None
        raise
    try:
        player = create_player(account=account, home_club=home_club, **profile)
    except DjangoValidationError as error:
        # create_player locks the Account, so a concurrent second create
        # lands here.
        if _is_duplicate_player(error):
            _take_hold(request, session, account)
            return _existing_player(account, payload)
        if _is_refused_age(error):
            raise _refuse(request, session) from None
        raise model_validation_error(error) from None
    _take_hold(request, session, account)
    return Status(201, my_player_out(player, player.privacy))


def _existing_player(account: "_User", payload: PlayerCreateIn) -> Status[MyPlayerOut]:
    """200 with the Account's existing Player (#476, ADR 0094).

    Only ``home_club``, when sent, changes, through ``update_profile`` as
    PATCH changes it (an unknown or malformed code is the same 422). The
    set-once fields and every other value in the body are ignored.
    """
    if payload.home_club is not None:
        club = _home_club(payload.home_club)
        try:
            with transaction.atomic():
                update_profile(
                    player=_own_player(account),
                    actor=account,
                    changes={"home_club": club},
                )
        except DjangoValidationError as error:
            raise model_validation_error(error) from None
        except NotOwnPlayer:
            # The Account was deactivated meanwhile: as if it had no Player.
            raise Http404 from None
    player = _own_player(account)
    return Status(200, my_player_out(player, player.privacy))


def _sends_profile(payload: PlayerCreateIn) -> bool:
    """Whether the create body sends any profile field (null is unsent)."""
    return any(getattr(payload, name) is not None for name in _PROFILE_FIELDS)


@me_router.get(
    "/signup-details",
    response={200: SignupDetailsOut, 404: ErrorResponse},
    operation_id="get_my_signup_details",
)
def get_my_signup_details(request: HttpRequest) -> SignupDetailsOut:
    """The details the signed-in Account gave at signup, while they wait.

    They wait when verifying the login address made no Player: the
    password changed after signup, so the details may not be the
    player's own (ADR 0094). The app shows them for the player to confirm
    (an empty ``POST /api/v1/me/player``) or replace (a create body with
    profile fields). 404, with one fixed message, when the Account's
    login address is not verified or no details wait.
    """
    account = request_account(request)
    details = (
        readable_signup_details(account)
        if has_verified_login_address(account)
        else None
    )
    if details is None:
        raise HttpError(404, SIGNUP_DETAILS_NOT_FOUND_MESSAGE)
    return SignupDetailsOut(
        first_name=details.first_name,
        last_name=details.last_name,
        birth_year=details.birth_year,
        birth_month=details.birth_month,
        gender_division=details.gender_division,
        city=details.city,
        region=details.region,
        estimated_rating=format_estimated_rating(details.estimated_rating),
    )


def _own_player(account: "_User") -> Player:
    """The Account's Player, with its privacy settings, or 404."""
    player = (
        Player.objects.select_related("privacy", "home_club")
        .filter(account=account)
        .first()
    )
    if player is None:
        raise Http404
    return player


@me_router.get(
    "/player",
    response={200: MyPlayerOut, 404: ErrorResponse},
    operation_id="get_my_player",
)
def get_my_player(request: HttpRequest) -> MyPlayerOut:
    """The signed-in Account's own Player, with every profile field and
    privacy setting. 404 when the Account has no Player."""
    player = _own_player(request_account(request))
    return my_player_out(player, player.privacy)


@me_router.get(
    "/player-code",
    response={200: MyPlayerCodeOut, 404: ErrorResponse},
    operation_id="get_my_player_code",
    auth=assistant_read_auth,
    throttle=AppOrAssistantThrottle(account_throttle),
)
@decorate_view(never_cache)
def get_my_player_code(request: HttpRequest) -> MyPlayerCodeOut:
    """Your own OPEN Code and the address of your public profile page, and
    nothing else. 404 when you have no player.
    """
    code = (
        Player.objects.filter(account=request_account(request))
        .values_list("public_code", flat=True)
        .first()
    )
    if code is None:
        raise Http404
    return MyPlayerCodeOut(
        player=code, profile_url=f"{settings.OPEN_PUBLIC_PROFILE_URL}{code}"
    )


CLUB_SETTING = "club_visibility"
# The earlier name of the same setting (#884, ADR 0173). It leaves the API no
# sooner than one release after the app uses the new one.
OLD_CLUB_SETTING = "home_club_visibility"
CLUB_SETTINGS_DISAGREE_MESSAGE = "Send club_visibility only, or the same value in both."


def _one_club_setting(sent: dict[str, object]) -> tuple[dict[str, object], str]:
    """The privacy changes with only the new name of the Clubs setting, and
    the name the caller knows it by, for a refusal.

    Both names with different values are a fixed 422, before any write.
    """
    if OLD_CLUB_SETTING not in sent:
        return sent, CLUB_SETTING
    changes = dict(sent)
    old = changes.pop(OLD_CLUB_SETTING)
    if CLUB_SETTING not in changes:
        changes[CLUB_SETTING] = old
        return changes, OLD_CLUB_SETTING
    if changes[CLUB_SETTING] != old:
        raise NinjaValidationError(
            [
                {
                    "loc": ("body", "privacy", OLD_CLUB_SETTING),
                    "type": "invalid",
                    "msg": CLUB_SETTINGS_DISAGREE_MESSAGE,
                }
            ]
        )
    return changes, CLUB_SETTING


def _privacy_error(
    error: DjangoValidationError, club_setting: str
) -> NinjaValidationError:
    """The 422 for a refused privacy change, with the Clubs setting at the
    name the caller sent."""
    if club_setting != CLUB_SETTING and hasattr(error, "error_dict"):
        error = DjangoValidationError(
            {
                club_setting if name == CLUB_SETTING else name: errors
                for name, errors in error.error_dict.items()
            }
        )
    return model_validation_error(error, ("body", "privacy"))


@me_router.patch(
    "/player",
    response={200: MyPlayerOut, 404: ErrorResponse},
    operation_id="update_my_player",
)
def update_my_player(request: HttpRequest, payload: PlayerUpdateIn) -> MyPlayerOut:
    """Change the signed-in Account's own profile fields and privacy settings.

    Only the fields sent change. The birth year and month and the gender
    division are set once, when the Player is created: sending any of
    them gets a 422, whatever the value (ADR 0023). So does the display name,
    which is built from the first and last name given
    at signup: ``privacy.name_format`` chooses "First Last" or "First L."
    and rebuilds the display name, and ``full`` is refused while the
    player is 13 to 17 (``name_format_locked``, ADR 0062). ``home_club``
    takes a Club OPEN Code, or null to remove it; an unknown or malformed code
    gets a 422, and so does a Club that is not available now, because an OPEN
    moderator took its page down. While the player's own Club is not available,
    ``home_club`` reads as null and the choice is kept: it comes back with the
    Club, unless another home club or null is sent, so send ``home_club`` only
    when the player changed it. ``recorded_match_emails`` takes only true or
    false, at
    any age, and turns off one email, never an in-app notification (issue
    #303). ``rating_change_emails`` works the same way for the daily rating
    change email (issue #58). ``estimated_rating`` takes only null, which
    removes the player's own estimate: any other value gets a 422, and a
    removed estimate cannot be given again (issue #862). Both kinds of change
    apply together or not at all: a 422 on either changes nothing. Each kind
    that changes records one Audit Event (profile changes by field name
    only). 404 when the Account has no Player.
    """
    account = request_account(request)
    player = _own_player(account)
    profile = payload.model_dump(exclude_unset=True)
    privacy, club_setting = _one_club_setting(profile.pop("privacy", None) or {})
    if "home_club" in profile:
        # A Club, or None to remove it (issue #157).
        profile["home_club"] = _home_club(profile["home_club"])
    try:
        with transaction.atomic():
            if profile:
                try:
                    update_profile(player=player, actor=account, changes=profile)
                except DjangoValidationError as error:
                    raise model_validation_error(error) from None
            if privacy:
                try:
                    update_privacy(player=player, actor=account, changes=privacy)
                except DjangoValidationError as error:
                    raise _privacy_error(error, club_setting) from None
    except NotOwnPlayer:
        # The Account was deactivated meanwhile: as if it had no Player.
        raise Http404 from None
    player = _own_player(account)
    return my_player_out(player, player.privacy)


# Profile pictures (#169, ADR 0107).

PICTURE_REPORT_EXISTS_MESSAGE = "You already have an open report on this picture."


class ProfilePictureThrottle(FixedWindowThrottle):
    """Per-Account picture uploads per day, from
    ``API_PROFILE_PICTURE_THROTTLE_PER_DAY``.

    One day window, counted by the Account's primary key, never its
    email. The rate is read on each request.
    """

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (("day", settings.API_PROFILE_PICTURE_THROTTLE_PER_DAY, DAY),)


class PictureReportThrottle(FixedWindowThrottle):
    """Per-Account picture reports per day, from
    ``API_PICTURE_REPORT_THROTTLE_PER_DAY``."""

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (("day", settings.API_PICTURE_REPORT_THROTTLE_PER_DAY, DAY),)


@me_router.post(
    "/player/picture",
    response={
        200: MyPlayerOut,
        403: ErrorResponse,
        404: ErrorResponse,
        413: ErrorResponse,
        503: ErrorResponse,
    },
    operation_id="upload_my_player_picture",
    throttle=ProfilePictureThrottle("profile_picture"),
)
def upload_my_player_picture(
    request: HttpRequest, file: File[UploadedFile]
) -> MyPlayerOut:
    """Set the signed-in Account's own profile picture, replacing any.

    ``file`` is a JPEG, PNG, or WebP picture of one frame, at most 5 MiB
    and 25 megapixels; anything else gets 422, and a larger body 413.
    OPEN stores it as two square WebP sizes with no metadata (no location
    or camera details), never the file as sent. 403 while the player
    is 13 to 17 or their birth year and month are not known, and after a
    moderator blocked uploads (``picture_upload_allowed`` is false then).
    404 when the Account has no Player. 503 when the picture storage
    fails; nothing is kept then. Limited per Account to a few uploads a
    day; past that the answer is 429 with a Retry-After header.
    """
    account = request_account(request)
    player = _own_player(account)
    refusal = pictures.upload_refusal(player)
    if refusal is not None:
        raise HttpError(403, refusal)
    try:
        with upload_errors():
            pictures.set_picture(player=player, actor=account, file=file)
    except pictures.UploadNotAllowed as error:
        raise HttpError(403, str(error)) from None
    except NotOwnPlayer:
        raise Http404 from None
    player = _own_player(account)
    return my_player_out(player, player.privacy)


@me_router.delete(
    "/player/picture",
    response={204: None, 404: ErrorResponse},
    operation_id="delete_my_player_picture",
)
def delete_my_player_picture(request: HttpRequest) -> Status[None]:
    """Remove the signed-in Account's own profile picture.

    204 whether or not there was one. The stored picture is deleted. 404
    when the Account has no Player.
    """
    account = request_account(request)
    player = _own_player(account)
    try:
        pictures.remove_picture(player=player, actor=account)
    except NotOwnPlayer:
        raise Http404 from None
    return Status(204, None)


@router.get(
    "/{code}/picture/{version}/{size}",
    response={304: None, 404: ErrorResponse, 503: ErrorResponse},
    operation_id="get_player_picture",
    openapi_extra=WEBP_RESPONSE,
)
def get_player_picture(
    request: HttpRequest, code: PlayerCode, version: str, size: PictureSize
) -> HttpResponse:
    """One size of a player's profile picture, as WebP.

    Use the URLs in a profile's ``picture``. The same 404 answers an
    unknown player, a version that is not the current picture's (replaced
    or removed), a picture the player's privacy settings hide from the
    viewer, and an inactive player. The answer may be kept only by the
    viewer's own browser, which must check it again each time: send its
    ETag back in ``If-None-Match`` to get 304. 503 when the picture
    storage fails.
    """
    viewer = request_account(request)
    player = get_by_public_code(
        Player.objects.select_related("account", "privacy"), code
    )
    if (
        not player.picture_version
        or not constant_time_compare(version, player.picture_version)
        or not pictures.picture_shown_to(player, viewer)
    ):
        raise Http404
    return picture_response(
        request, key=player.picture_key, version=player.picture_version, size=size
    )


@router.post(
    "/{code}/picture/reports",
    response={
        201: PictureReportOut,
        404: ErrorResponse,
        409: ErrorResponse,
    },
    operation_id="report_player_picture",
    openapi_extra=conflict_responses(ConflictCode.PICTURE_REPORT_EXISTS),
    throttle=PictureReportThrottle("picture_report"),
)
def report_player_picture(
    request: HttpRequest, code: PlayerCode, payload: PictureReportIn
) -> Status[PictureReportOut]:
    """Report a player's profile picture to OPEN Moderators.

    For a signed-in Account with a Player, about a picture it can see now.
    The same 404 answers an unknown player, one with no picture or one
    hidden from the Account, the Account's own picture, and an Account
    with no Player. 409 while the Account's earlier report on this
    player's picture is open. Limited per Account to a few reports a day;
    past that the answer is 429 with a Retry-After header. The player
    never learns who reported them.
    """
    account = request_account(request)
    player = get_by_public_code(Player.objects.only("pk"), code)
    try:
        report = report_picture(
            player.pk, actor=account, reason=PictureReportReason(payload.reason)
        )
    except ReportRefused:
        raise Http404 from None
    except ReportExists:
        raise Conflict(
            ConflictCode.PICTURE_REPORT_EXISTS, PICTURE_REPORT_EXISTS_MESSAGE
        ) from None
    return Status(
        201,
        PictureReportOut(
            player=code,
            reason=PictureReportReason(report.reason),
            created_at=report.created_at,
        ),
    )
