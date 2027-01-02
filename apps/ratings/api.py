"""Rating endpoints at /api/v1/players/ (issues #53, #359, #56, #174), player
rankings at /api/v1/rankings (#259), and the public rating status at
/api/v1/status/ (#140).

Every operation on ``router`` needs sign-in (``account_auth``) and shares
the per-Account throttle of every signed-in operation
(``account_throttle``, ADR 0030). The rating lookup and the rating history
also take an AI assistant's API token, which counts apart (issue #946, ADR
0192).

The rating lookup (``get_player_ratings``) shows a player's current
Ratings to every signed-in, active Account while the player's Account is
active, players aged 13 to 17 included, with no setting
(``PlayerPrivacy.shown_to_signed_in``, ADR 0097). It reads no age, so the
answer never changes on a birthday. A player whose Account is inactive
gets the same 404 as an unknown or malformed code, so the answer never
reveals that such a player exists (ADR 0008). Singles and doubles are
the only official OPEN ratings; mixed, men's, and women's doubles are
category stats, and every item says which with ``official`` (ADR 0103).
A doubles category value names the player's gender division
(ADR 0024), so another Account gets those formats only while the player's
``gender_division_visibility`` shows it the division, and otherwise only
``singles`` and ``doubles`` (``SHARED_KEYS``). The rating history follows
the same rule, filtered in SQL so a page's ``count`` never counts a hidden
row. Each rating carries the stored
``matches_played`` and ``last_played`` (issue #405): another Account gets
them only on ``singles`` and ``doubles``, null on a doubles category, whose
count or date could be tied to the player's matches and name their
category (ADR 0024, ADR 0073). ``reliability_path`` (issue #567, ADR 0163)
follows the same rule. Each singles and doubles rating also
carries a ``percentile`` (issue #57, ADR 0109), from
``apps.ratings.percentiles``: the stored value, only while the player is
in the population now, the same for every viewer; null otherwise and on a
doubles category.

A player's peak ratings (``get_player_peak_ratings``, issue #174, ADR 0079)
follow the rating lookup's visibility exactly, formats included. The values
are the same for every viewer (``apps.ratings.peaks``), and only a match that
left the player with a reliability of ``RELIABLE_FROM`` or more counts, which
the answer gives as ``minimum_reliability`` (issue #866). The dates are the
player's own; another Account, and the preview, get one only on ``singles``,
and only when the opponent's ratings are shown to them. Never decide here,
or anywhere, who may enter a division.

A player's rating history (``list_player_rating_history``) is shown the
same way as the rating lookup and match history
(``PlayerPrivacy.shown_to_signed_in``, ADR 0097), with the same 404 for a
player whose Account is inactive. Only a live update's item names its
Match (issue #359), and only when the viewer could find that Match in the
player's match history (``list_player_matches``): for the player, except
in a preview with ``view_as`` (below); for another Account only when the
Match is confirmed now, it is a singles Match (a doubles Match's rating
format names its players' gender divisions, ADR 0024), and every other
player's current ratings and rating history are shown to the viewer
(``apps.ratings.stats.rating_shown_to``: their Account is active; the
delta, the scores, and the public engine config would let it solve for
their rating at the match date). Otherwise
``match`` is null; the change is still shown. A doubles Match's
code stays out although the match list, which shows each Match's rating
change, now lets a viewer work its category out in some cases (ADR 0156,
accepted by the owner).

A player's stats (``get_player_stats``, issue #359) follow the player's
``stats_visibility`` the same way, with the same 404. They count counted
matches only, and average only the partner and opponent ratings the
viewer may see, each mean with its reliability (``apps.ratings.stats``).
Another Account gets only the ``singles`` and ``doubles`` keys (a doubles
category names gender divisions, ADR 0024).

A player's partner records (``list_player_partner_stats``, issue #56,
ADR 0078) list each partner of the player's counted doubles matches with
the matches played, won, and lost together, never by doubles category.
The player's own Account sees them, unless it asks for a preview with
``view_as`` (below). Another Account sees them only while the player's
``stats_visibility`` allows it (ADR 0097: the match history, which names
every partner too, no longer has a setting). A partner whose Account is
inactive has no name or code, and all of them are merged into one item,
last, "Deleted player" or "Inactive player" (``apps.ratings.records``).
Only the player's own answer has ``versus_expected`` (issue #732), their
team's results with each partner against what the engine expected, and is
sent with ``Cache-Control: no-store``. In every other answer, the preview
included, the key is absent.

A head-to-head record (``get_player_head_to_head``) counts the counted
matches where two players were on opposite teams, from the first
player's side: overall, singles, and overall doubles. When the viewer is
one of the two, no setting is read: they played in every match counted.
The other one's Account must still be active. Anyone else needs both
players' ``stats_visibility`` to allow it. Both operations give every
refusal the same 404 as an unknown or malformed code.

A player's results against what their rating predicted
(``get_player_performance``, issue #55, ADR 0162) are for the player only:
the code is looked up among the signed-in Account's own Player, so any
other code gets the 404 of an unknown one, before the range is checked. It
takes no ``view_as``. ``apps.ratings.performance`` says which matches are
left out.

Every rating comes with its reliability and ``demonstration: true``
(``apps.ratings.schemas``).

The rating lookup, the peak ratings, the rating history, the stats, the
partner records, and the head-to-head record, like the profile and the
match history, take ``view_as=signed_in``: with the caller's own Player's
code, each answers as it answers another signed-in Account that played none
of the matches, through the same code (``apps.players.preview``, #440).

Player rankings (``list_rankings``, on ``rankings_router``, issue #259,
ADR 0074, and #322, ADR 0077) list the established ratings in one rating
format, best first, optionally in one region and city. Every candidate
comes from ``apps.ratings.rankings.ranking_candidates``, the one
eligibility function, which reads no age. Sign-in only, no partner path,
its own per-Account throttle (``RankingThrottle``, from settings) in place
of the Account throttle, a page size and depth from settings, and
``Cache-Control: no-store``.

A Partner Application's rating reads (#83) are on ``partner_router``,
mounted at /api/v1/partner/, each with ``PartnerAuth`` for
``ratings:read`` and ``partner_throttle``: the batch lookup
(``lookup_partner_ratings``), one player's ratings
(``get_partner_player_ratings``), and their rating history
(``list_partner_player_rating_history``), and the same batch lookup with
its values in a JSON body (``lookup_partner_ratings_by_body``, a read
under ``ratings:read`` that changes nothing), for platform player IDs too
long to fit in a request line. A partner never sees more than
a signed-in Account: a player is shown only when
``apps.players.sharing.ratings_shared_with_partners`` allows it, and the
history only when ``rating_history_shared_with_partners`` does. Any other
player is answered exactly like an unknown one. Only the singles and
doubles formats (``SHARED_KEYS``) are read, in SQL: a doubles category
names the player's gender division, which no rating read gives a partner
(ADR 0024). A partner history item has no match field
(``PartnerRatingHistoryItemOut``). The batch takes at most
``PARTNER_RATINGS_MAX`` values, and platform player IDs only with an
Organizer that owns or granted the application; every refusal is
decided from the request and that Organizer alone, before any Player or
link is read (``apps.ratings.partner_reads``). ``include_peaks`` on either
batch operation adds each found player's singles and doubles peak ratings,
from the same matches as the player's own (#866), with no date (#174).

A match prediction (``get_match_prediction``, on ``me_router``, mounted at
/api/v1/me/, #261, ADR 0146) gives the signed-in player's team its chance
to win a singles or doubles match, from the stored ratings through the
engine (``apps.ratings.predictions``). Sign-in only, the Account throttle,
no partner path, and ``Cache-Control: no-store``. A malformed code gets
the 404 first, then a request wrong in itself its 422, then a player who is
unknown or not shown to the caller the same 404, before any rating is read.

A score simulation (``get_rating_simulation``, on ``me_router``, #736, ADR
0160) gives the signed-in player's own rating change for one finished score,
from the engine's saved state (``apps.ratings.simulations``). It follows the
prediction's order of answers, with its own per-Account throttle
(``RatingSimulationThrottle``, from settings) in place of the Account
throttle, since each one loads the engine's whole saved state.

The rating status (``status_ratings``, on ``status_router``) is public: no
sign-in, only the per client IP throttle (``ClientIPThrottle``, ADR 0030),
and ``Cache-Control: no-store``. It returns times, an age, and versions
only (``apps.ratings.freshness``, ADR 0069).
"""

from typing import TYPE_CHECKING, Annotated

from django.conf import settings
from django.db.models import (
    Case,
    CharField,
    Exists,
    F,
    Q,
    QuerySet,
    Value,
    When,
)
from django.db.models.expressions import Expression
from django.http import Http404, HttpRequest, HttpResponse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from ninja import Query, Router
from ninja.decorators import decorate_view
from ninja.errors import HttpError
from ninja.errors import ValidationError as NinjaValidationError
from ninja.pagination import paginate
from ninja.params.functions import Query as QueryParam

from apps.matches.api import request_account
from apps.matches.models import MatchStatus, RatingFormat
from apps.matches.played_range import ActivityRangeRefused, activity_range
from apps.matches.schemas import player_out
from apps.matches.services import MatchValidationError
from apps.matches.submission_format import PlatformPlayerId
from apps.partners.assistant_auth import assistant_read_auth
from apps.partners.auth import PartnerAuth, partner_application
from apps.partners.scopes import Scope
from apps.partners.throttles import AppOrAssistantThrottle
from apps.players.models import Player
from apps.players.preview import VIEW_AS_DESCRIPTION, ViewAs, read_viewer
from apps.players.sharing import (
    rating_history_shared_with_partners,
    ratings_shared_with_partners,
)
from apps.public_ids.api import PublicCodePath, get_by_public_code
from apps.public_ids.codes import CodeType
from apps.ratings.cache import PERCENTILES_SCOPE, cached_schema, player_scope
from apps.ratings.freshness import rating_freshness
from apps.ratings.models import RatingChangeKind, RatingHistory, RatingState
from apps.ratings.pagination import (
    VISIBLE_MATCH,
    PartnerRatingHistoryPagination,
    RatingHistoryPagination,
)
from apps.ratings.partner_reads import (
    acting_organizer,
    partner_players,
    partner_ratings,
)
from apps.ratings.peaks import player_peaks
from apps.ratings.percentiles import SHOWN_PERCENTILE, with_shown_percentile
from apps.ratings.performance import player_performance
from apps.ratings.predictions import (
    PredictionNotFound,
    PredictionRefused,
    PredictionUnavailable,
    predict_match,
)
from apps.ratings.rankings import ranking_page
from apps.ratings.records import head_to_head, partner_records
from apps.ratings.schemas import (
    DEMONSTRATION_RATINGS,
    LOOKUP_INCLUDE_PEAKS,
    PARTNER_RATINGS_MAX,
    PARTNER_RATINGS_ORGANIZER_MESSAGE,
    PARTNER_RATINGS_ORGANIZER_MISSING_MESSAGE,
    PREDICTION_UNAVAILABLE_MESSAGE,
    SIMULATION_UNAVAILABLE_MESSAGE,
    HeadToHeadOut,
    MatchPredictionOut,
    MatchPredictionQuery,
    PartnerRatingHistoryItemOut,
    PartnerRatingsLookupIn,
    PartnerRatingsOut,
    PerformanceQuery,
    PlayerPartnerStatsOut,
    PlayerPeakRatingsOut,
    PlayerPerformanceOut,
    PlayerRatingLookupOut,
    PlayerRatingsOut,
    PlayerStatsOut,
    RankingOut,
    RankingQuery,
    RatingHistoryItemOut,
    RatingSimulationOut,
    RatingSimulationQuery,
    RatingStatusOut,
    format_stats_out,
    head_to_head_out,
    lookup_rating_out,
    partner_ratings_count_problem,
    partner_record_out,
    player_peak_ratings_out,
    player_performance_out,
    ranking_out,
    rating_out,
)
from apps.ratings.shown import with_rating_before
from apps.ratings.simulations import SimulationUnavailable, simulate_score
from apps.ratings.stats import SHARED_KEYS, others_with_hidden_ratings, player_stats
from config.api_errors import ErrorResponse
from config.auth import account_auth
from config.throttling import (
    DAY,
    MINUTE,
    ClientIPThrottle,
    FixedWindowThrottle,
    Windows,
    account_bucket,
    account_throttle,
    partner_throttle,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

router = Router(tags=["ratings"], auth=account_auth, throttle=account_throttle)
# Public: no sign-in, throttled per client IP only.
status_router = Router(tags=["status"])
# Player rankings at /api/v1/rankings (issue #259): sign-in, and the
# operation's own throttle in place of the router's.
rankings_router = Router(
    tags=["rankings"], auth=account_auth, throttle=account_throttle
)
# A Partner Application's rating reads at /api/v1/partner/ (issue #83).
partner_router = Router(tags=["partner"])
# The signed-in player's match prediction (issue #261) and score simulation
# (issue #736) at /api/v1/me/.
me_router = Router(tags=["ratings"], auth=account_auth, throttle=account_throttle)


class RankingThrottle(FixedWindowThrottle):
    """Per-Account limits on rankings: a minute and a day window (ADR 0074).

    The rates come from ``API_RANKING_THROTTLE_PER_MINUTE`` and
    ``API_RANKING_THROTTLE_PER_DAY``, read on each request. Counted by the
    Account's primary key, never its email, like every API throttle. Only
    ``list_rankings`` uses it: a Club's ranking counts in
    ``club_members_throttle`` with the member list (ADR 0175). The
    operation passes it itself, so it replaces the router's
    Account throttle: rankings never spend the Account's budget for other
    operations, and the Account throttle never lets a scraper past these
    tighter limits.
    """

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.API_RANKING_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.API_RANKING_THROTTLE_PER_DAY, DAY),
        )


class RatingSimulationThrottle(FixedWindowThrottle):
    """Per-Account limits on score simulations (ADR 0160).

    The rates come from ``API_RATING_SIMULATION_THROTTLE_PER_MINUTE`` and
    ``API_RATING_SIMULATION_THROTTLE_PER_DAY``, read on each request, and
    counted by the Account's primary key. The operation passes it itself, so
    it replaces the router's Account throttle. It is tighter, since each
    simulation loads the engine's whole saved state.
    """

    def bucket(self, request: HttpRequest) -> str | None:
        return account_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.API_RATING_SIMULATION_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.API_RATING_SIMULATION_THROTTLE_PER_DAY, DAY),
        )


PlayerCode = Annotated[str, PublicCodePath(CodeType.PLAYER)]
# A player read's preview option (``apps.players.preview``).
_VIEW_AS_QUERY = QueryParam(None, description=VIEW_AS_DESCRIPTION)


@router.get(
    "/{code}/ratings",
    response={200: PlayerRatingLookupOut, 404: ErrorResponse},
    operation_id="get_player_ratings",
    auth=assistant_read_auth,
    throttle=AppOrAssistantThrottle(account_throttle),
)
def get_player_ratings(
    request: HttpRequest, code: PlayerCode, view_as: ViewAs | None = _VIEW_AS_QUERY
) -> PlayerRatingLookupOut:
    """A player's current Ratings, one per rating format the player has.

    Singles and doubles are the two official OPEN ratings. Mixed, men's, and
    women's doubles are category stats, not official OPEN ratings: each
    item's official says which, so the app can show the category stats
    apart. Every signed-in player sees them, players aged 13 to 17 included.
    Anyone else gets the mixed, men's, and women's doubles category stats
    only while the player's gender division setting shows them the division,
    since those formats name it; otherwise only singles and doubles. Each
    rating comes with its reliability: the OPEN standard requires any app
    that shows an OPEN rating to show its reliability next to it. While no OPEN
    rating is live, label it "Pilot rating". Do not show players the word
    "provisional": for a rating that is not established, the reliability level
    already says so. Confirmed self-reported matches count, but less than
    matches from an organized event. Reliability for a player with only
    self-reported matches stays below 60, however many they play: 60 or more
    needs at least 3 matches from a tournament, a league, or verified rec play
    in the same rating format. A value stored before this rule started can show
    more. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change. Each rating also gives how many
    matches it rests on, the date of the latest one, and an estimate of what
    would raise its reliability: the player sees all three, except in a preview
    with view_as; anyone else sees them only on the singles and doubles
    ratings, and gets null on mixed, men's, and women's doubles. An unknown or
    malformed code and a player whose Account is inactive get the same 404.
    With ``view_as=signed_in``, the player sees their own ratings as another
    signed-in player sees them.

    Singles and doubles also carry a percentile: the share of the other
    players in that rating's population rated lower, from 0 to 100: 100
    only when the rating is above every other player's in the population,
    0 when no other rating is lower; equal ratings get the same value. It is
    a stat, not a rating, refreshed every 15 minutes, and the same for
    every viewer. It is null on mixed, men's, and women's doubles, and
    whenever the player is not in the population: a rating that is not
    established or is provisional, a player not in rankings, or fewer
    than 20 players in the rating format. A player aged 13 to 17 is not in
    rankings, because the ranking setting is private and locked before
    18.
    """
    viewer = read_viewer(request_account(request), code, view_as)
    player = get_by_public_code(
        Player.objects.select_related("account", "privacy"), code
    )
    if not player.privacy.shown_to_signed_in(viewer):
        raise Http404
    own = viewer.pk == player.account_id
    shown_formats = _shown_formats(player, viewer)

    def build() -> PlayerRatingLookupOut:
        # The percentile is read in the same query, and shown only while
        # the player is in the population now (#57, ADR 0109).
        states = with_shown_percentile(
            RatingState.objects.filter(player=player, **shown_formats)
        ).order_by("rating_format")
        return PlayerRatingLookupOut(
            code=player.public_code,
            profile_url=f"{settings.OPEN_PUBLIC_PROFILE_URL}{player.public_code}",
            demonstration=DEMONSTRATION_RATINGS,
            ratings={
                RatingFormat(state.rating_format): lookup_rating_out(
                    state, own=own, percentile=getattr(state, SHOWN_PERCENTILE)
                )
                for state in states
            },
        )

    # Cached only after the visibility check, which runs on every request.
    # The viewer class names everything else that changes the answer: the
    # player's own view, another Account shown every format, or another
    # Account shown only SHARED_KEYS (ADR 0108). Every stored percentile
    # shares one scope, which the percentile refresh clears when it
    # changes any (#57); the same value goes to every viewer class.
    if own:
        variant = "own"
    elif shown_formats:
        variant = "shared"
    else:
        variant = "every-format"
    response = cached_schema(
        namespace="player-ratings",
        scopes=(player_scope(player.public_code), PERCENTILES_SCOPE),
        variant=variant,
        schema=PlayerRatingLookupOut,
        build=build,
    )
    # From settings, so never from an entry stored before a change to them.
    return response.model_copy(
        update={
            "profile_url": f"{settings.OPEN_PUBLIC_PROFILE_URL}{player.public_code}"
        }
    )


@router.get(
    "/{code}/peak-ratings",
    response={200: PlayerPeakRatingsOut, 404: ErrorResponse},
    operation_id="get_player_peak_ratings",
)
def get_player_peak_ratings(
    request: HttpRequest, code: PlayerCode, view_as: ViewAs | None = _VIEW_AS_QUERY
) -> PlayerPeakRatingsOut:
    """A player's highest ratings, in each rating format they have one in.

    Two peaks for each format. `window_peak` is the highest rating from a
    match played in the last `window_days` days. An organizer can use it to
    check which division a player may enter, since it stays up when the
    rating drops, until the match that set it leaves the window. Look at the
    current rating too: after a new match it can be higher than the peak.
    `lifetime_high` is the highest from any date, a stat for a profile.
    OPEN does not decide who may enter an event.

    A peak is the rating right after one match, as it is shown, from the
    newest replay of the match ledger, which `replay` names. A match counts
    in the window by the date it was played.

    Only matches after which the player's reliability was
    `minimum_reliability` or more count, so a guess from a player's first
    matches is never a peak. No singles or doubles peak means not enough
    reliable matches yet, not a low rating. Matches since the last replay are
    not in yet, so look at the current rating and its reliability.

    A new match sets no peak until the next replay. That can take up to
    about a week, though a change such as a void, a dispute, a correction,
    or a match entered late asks for a replay at once. A match that a player
    disputes, or that is held as a possible duplicate, does not count while
    that is open, and never again if it ends voided. So a peak can go down.
    A voided match sets no peak. After the next replay nothing is left of
    it, or of the wrong scores of a corrected match, in any peak. That replay
    can also lower the reliability after later matches, so that they stop
    counting for a peak.

    Each peak comes with its own reliability: the OPEN standard requires any
    app that shows an OPEN rating to show its reliability next to it. No OPEN
    rating is live yet, so every rating carries ``demonstration: true`` and can
    change. Singles and doubles are the two official OPEN ratings. Anyone but
    the player gets the mixed, men's, and women's doubles category stats only
    while the player's gender division setting shows them the division, since
    those formats name it.

    Every signed-in player sees the peaks, of players aged 13 to 17 too.
    `reached_on`, the date of the match, is for the player. Anyone else gets
    it only on singles, and only when they can see the opponent's ratings:
    a doubles date could name the category of the match. An unknown or
    malformed code and a player whose Account is inactive get the same 404.
    With ``view_as=signed_in``, the player sees their own peaks as another
    signed-in player sees them.
    """
    viewer = read_viewer(request_account(request), code, view_as)
    player = get_by_public_code(
        Player.objects.select_related("account", "privacy"), code
    )
    if not player.privacy.shown_to_signed_in(viewer):
        raise Http404
    formats = SHARED_KEYS if _shown_formats(player, viewer) else tuple(RatingFormat)
    return player_peak_ratings_out(
        player.public_code, player_peaks(player, viewer, formats=formats)
    )


@router.get(
    "/{code}/rating-history",
    response={200: list[RatingHistoryItemOut], 404: ErrorResponse},
    operation_id="list_player_rating_history",
    auth=assistant_read_auth,
    throttle=AppOrAssistantThrottle(account_throttle),
)
@paginate(RatingHistoryPagination)
def list_player_rating_history(
    request: HttpRequest, code: PlayerCode, view_as: ViewAs | None = _VIEW_AS_QUERY
) -> QuerySet[RatingHistory]:
    """Every change to a player's ratings you may see, newest first: every
    format for the player, and for anyone else singles and doubles, plus
    the doubles categories while the gender division is shown to them.

    Singles and doubles are the two official OPEN ratings. Changes in mixed,
    men's, and women's doubles are changes to category stats, not to an
    official OPEN rating: each item's official says which.

    Each change comes with its reliability: the OPEN standard requires any
    app that shows an OPEN rating to show its reliability next to it. While no
    OPEN rating is live, label it "Pilot rating". Do not show players the word
    "provisional": for a rating that is not established, the reliability level
    already says so. Confirmed self-reported matches count, but less than
    matches from an organized event. Reliability for a player with only
    self-reported matches stays below 60, however many they play: 60 or more
    needs at least 3 matches from a tournament, a league, or verified rec play
    in the same rating format. A value stored before this rule started can show
    more. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change. Every signed-in player sees it,
    players aged 13 to 17 included; a player whose Account is inactive gets
    404, as for an unknown code. Anyone else gets the changes in mixed, men's,
    and women's doubles only while the player's gender division setting shows
    them the division, since those formats name it; otherwise only singles and
    doubles, and the count leaves the others out.

    A live update names the match behind it and the change it made. The
    player sees the match code, except in a preview with ``view_as``.
    Anyone else sees it only for a
    live update from a singles match that is confirmed now, while the
    opponent's Account is active; otherwise it is null. A doubles match's
    code is never shown to anyone else, since its rating format names the
    players' gender divisions. A replay or removed row names neither.

    With ``view_as=signed_in``, the player sees their own history as
    another signed-in player sees it.
    """
    viewer = read_viewer(request_account(request), code, view_as)
    player = get_by_public_code(
        Player.objects.select_related("account", "privacy"), code
    )
    if not player.privacy.shown_to_signed_in(viewer):
        raise Http404
    return (
        with_rating_before(
            RatingHistory.objects.filter(
                player=player, **_shown_formats(player, viewer)
            )
        )
        .annotate(**{VISIBLE_MATCH: _visible_match(player, viewer)})
        .order_by("-created_at", "-id")
    )


def _shown_formats(player: Player, viewer: "_User") -> dict[str, object]:
    """A filter on ``rating_format`` for the formats ``viewer`` may see.

    The player sees every format. A category stat (a value in a doubles
    category) names the player's gender division (ADR 0024), so another Account sees those
    formats only while the player's ``gender_division_visibility`` shows it
    the division; otherwise only ``SHARED_KEYS``. The filter runs in SQL,
    so a history page's count never counts a hidden row. No age is read.
    """
    if viewer.pk == player.account_id or player.privacy.visible_to(
        "gender_division_visibility", viewer
    ):
        return {}
    return {"rating_format__in": SHARED_KEYS}


def _visible_match(player: Player, viewer: "_User") -> Expression:
    """The match code of a history row as ``viewer`` may see it.

    Only a live update row has a code, for every viewer: the database
    lets a replay row name a Match, and the services never write one.
    The player sees every live update's code. Another Account sees one
    only as ``list_player_matches`` shows that match to it: only for a
    confirmed match (the caller has already checked that the player's
    history is shown to it). And only for a singles match: a doubles
    match's rating format names its players' gender divisions (ADR 0024),
    which the match history would then tie to its four players. The code
    stays out although the match list, which shows each match's rating
    change, now lets a viewer work the category out in some cases (ADR
    0156, accepted by the owner). And only when it may see every other
    player's current ratings and rating history (``rating_shown_to``, ADR
    0097: their Account is active): the delta and values, the scores, and
    the public engine config would let it solve for their rating at the
    match date.
    """
    live = Q(kind=RatingChangeKind.LIVE_UPDATE)
    code = F("match__public_code")
    if viewer.pk == player.account_id:
        return Case(
            When(live, then=code), default=Value(None), output_field=CharField()
        )
    # Their current ratings and their rating history must be shown to the
    # viewer: the code dates a rating the delta lets it solve for.
    hidden_rating = others_with_hidden_ratings(player, viewer)
    return Case(
        When(
            live & ~Exists(hidden_rating),
            match__status=MatchStatus.CONFIRMED,
            match__rating_format=RatingFormat.SINGLES,
            then=code,
        ),
        default=Value(None),
        output_field=CharField(),
    )


@router.get(
    "/{code}/stats",
    response={200: PlayerStatsOut, 404: ErrorResponse},
    operation_id="get_player_stats",
)
def get_player_stats(
    request: HttpRequest, code: PlayerCode, view_as: ViewAs | None = _VIEW_AS_QUERY
) -> PlayerStatsOut:
    """A player's stats in each rating format, from counted matches only.

    Matches, wins, losses, games, and points, with points per game and the
    share of points won, plus the mean current rating of the player's
    partners and opponents in doubles formats, each with the mean
    reliability of the same players: the OPEN standard requires any app
    that shows an OPEN rating to show its reliability next to it. No OPEN rating
    is live yet, so every rating carries ``demonstration: true`` and can change.
    A doubles match counts under its own rating format and under overall
    doubles. Only ratings the viewer may see go into a mean. Singles and doubles
    are the two official OPEN ratings; mixed, men's, and women's doubles entries
    are category stats.

    The player sees their own stats, in every rating format, unless they
    ask for a preview with ``view_as``.
    Anyone else signed in sees them only when the player's stats setting
    is signed-in players, and gets 404, as for an unknown code, when it is
    private or the player's Account is inactive. They get singles and
    overall doubles only, since mixed, men's, and women's doubles name the
    players' gender divisions. With ``view_as=signed_in``, the player sees
    their own stats as another signed-in player sees them.
    """
    viewer = read_viewer(request_account(request), code, view_as)
    player = get_by_public_code(
        Player.objects.select_related("account", "privacy"), code
    )
    if not player.privacy.visible_to("stats_visibility", viewer):
        raise Http404
    return PlayerStatsOut(
        code=player.public_code,
        demonstration=DEMONSTRATION_RATINGS,
        stats={
            key: format_stats_out(found)
            for key, found in player_stats(player, viewer).items()
        },
    )


# A player's partners and opponents are named by their match history,
# which every signed-in Account sees (ADR 0097), so only the stats setting
# is read.
_RECORD_SETTINGS = ("stats_visibility",)


def _records_shown(player: Player, viewer: "_User") -> bool:
    return all(player.privacy.visible_to(name, viewer) for name in _RECORD_SETTINGS)


@router.get(
    "/{code}/stats/partners",
    response={200: PlayerPartnerStatsOut, 404: ErrorResponse},
    operation_id="list_player_partner_stats",
    exclude_unset=True,
)
def list_player_partner_stats(
    request: HttpRequest,
    response: HttpResponse,
    code: PlayerCode,
    view_as: ViewAs | None = _VIEW_AS_QUERY,
) -> dict[str, object]:
    """A player's record with each partner, from counted doubles matches.

    Matches played, won, and lost together, with every doubles match
    counted whatever its rating format. Most matches first, then most
    wins, then by the partner's OPEN Code. Every partner whose Account is
    inactive is merged into one item with no code, last. It is named
    "Deleted player" when all of those accounts were deleted, else
    "Inactive player".

    The player sees their own, unless they ask for a preview with
    ``view_as``. Anyone else signed in sees them only
    when the player's stats setting is signed-in players, and gets 404, as
    for an unknown code, otherwise or when the player's Account is
    inactive. With ``view_as=signed_in``, the player sees their own as
    another signed-in player sees them.

    Only in your own list, each partner with a code also has
    `versus_expected`: your team's results in matches you played together,
    against what the rating engine expected. The average is the plain mean
    of the differences, once at least 5 matches can be compared. It does
    not rate you or your partner, and it never changes the order. Anyone
    else's answer, and your preview, have no such field. No OPEN rating is live
    yet, so every rating carries ``demonstration: true`` and can change. Your
    own list is sent with Cache-Control: no-store.
    """
    viewer = read_viewer(request_account(request), code, view_as)
    player = get_by_public_code(
        Player.objects.select_related("account", "privacy"), code
    )
    if not _records_shown(player, viewer):
        raise Http404
    # From the viewer, never the request's Account: a preview is not one's own.
    own = viewer.pk == player.account_id
    if own:
        add_never_cache_headers(response)
    # With ``exclude_unset``, an answer that is not the player's own has no
    # ``versus_expected`` key.
    return PlayerPartnerStatsOut(
        code=player.public_code,
        partners=[
            partner_record_out(found, versus_expected=own)
            for found in partner_records(player, viewer, versus_expected=own)
        ],
    ).model_dump(exclude_unset=True)


@router.get(
    "/{code}/stats/head-to-head/{opponent_code}",
    response={200: HeadToHeadOut, 404: ErrorResponse},
    operation_id="get_player_head_to_head",
)
def get_player_head_to_head(
    request: HttpRequest,
    code: PlayerCode,
    opponent_code: PlayerCode,
    view_as: ViewAs | None = _VIEW_AS_QUERY,
) -> HeadToHeadOut:
    """A player's record against one opponent, from the player's side.

    Counted matches where the two were on opposite teams: overall, in
    singles, and in doubles, whatever each doubles match's rating format.

    Either of the two players sees it whatever their settings, while the
    other one's Account is active. Anyone else signed in sees it only when
    both players' stats settings are signed-in players. Every other case,
    and an unknown or malformed code, gets the same 404.

    With ``view_as=signed_in`` and ``code`` the caller's own player, the
    caller sees the record as another signed-in player sees it.
    """
    viewer = read_viewer(request_account(request), code, view_as)
    players = Player.objects.select_related("account", "privacy")
    player = get_by_public_code(players, code)
    opponent = get_by_public_code(players, opponent_code)
    if viewer.pk in (player.account_id, opponent.account_id):
        # The viewer played in every match counted, so no setting is read.
        other = opponent if viewer.pk == player.account_id else player
        if not other.account.is_active:
            raise Http404
    elif not (_records_shown(player, viewer) and _records_shown(opponent, viewer)):
        raise Http404
    return head_to_head_out(
        player.public_code,
        player_out(opponent, viewer),
        head_to_head(player, opponent),
    )


@router.get(
    "/{code}/stats/performance",
    response={200: PlayerPerformanceOut, 404: ErrorResponse},
    operation_id="get_player_performance",
)
@decorate_view(never_cache)
def get_player_performance(
    request: HttpRequest, code: PlayerCode, query: Query[PerformanceQuery]
) -> PlayerPerformanceOut:
    """How you did against what your rating predicted, match by match.

    For each of your matches that count toward ratings, in singles or in
    doubles: the share of the points the rating engine expected your team
    to win, and the share it rated your team on. The average is the plain
    mean of the differences, once at least 5 matches can be compared.

    The expected share comes from the ratings before the match, as the
    newest recalculation has them. A recalculation rates every match
    again, so a value for a past match can change. No OPEN rating is live yet,
    so every rating carries ``demonstration: true`` and can change.

    You see your own only. Any other player's code gets 404, as for an
    unknown code. A match with a player whose account is inactive is not
    listed, only counted.

    Leave out both dates for the last year. A range is at most 366 days,
    both ends included. A longer one, or an end before its start, gets
    422. Not stored by clients: the answer is sent with Cache-Control:
    no-store.
    """
    account = request_account(request)
    # Only the Account's own Player is ever looked up, so another player's
    # code cannot be told from an unknown one.
    player = get_by_public_code(Player.objects.filter(account=account), code)
    try:
        asked = activity_range(query.start_date, query.end_date)
    except ActivityRangeRefused as refused:
        raise _refused(
            ("query", refused.field), refused.code, refused.message
        ) from None
    return player_performance_out(
        player.public_code,
        query.format,
        asked,
        player_performance(player, account, query.format, asked.start, asked.end),
    )


@rankings_router.get(
    "",
    response={200: RankingOut, 429: ErrorResponse},
    operation_id="list_rankings",
    throttle=RankingThrottle("rankings"),
)
@decorate_view(never_cache)
def list_rankings(request: HttpRequest, query: Query[RankingQuery]) -> RankingOut:
    """The established ratings in one official rating, best first.

    Only the two official OPEN ratings, singles and doubles, have rankings.
    Mixed, men's, and women's doubles are category stats and have none:
    rating_format mixed_doubles, doubles_men, or doubles_women gets 422. Optionally only players in one region, or one
    city in a region, who show their city and region to signed-in players.
    A player appears only while their Account is active, they have not left
    rankings (privacy ranking_visibility, and area_ranking_visibility for an
    area), and the engine labels their rating established. Players aged 13 to 17 never
    appear: ranking_visibility starts private for them and cannot be
    changed to signed_in before 18. Turning 18 adds no one: a player
    appears only once they choose to join rankings. The viewer's own
    entry follows the same rules. Ordered by rating, then reliability, then OPEN Code;
    exactly equal ratings share a rank, and ranks count only the players
    shown. No total count. An area with too few players lists no one.

    Ratings are provisional between replays: each entry says whether its
    rating holds live updates not yet replayed. The OPEN standard requires
    any app that shows an OPEN rating to show its reliability next to it.
    Confirmed self-reported matches count, but less than matches from an
    organized event, and never make a rating established on their own.
    Reliability for a player with only self-reported matches stays below 60,
    however many they play: 60 or more needs at least 3 matches from a
    tournament, a league, or verified rec play in the same rating format.
    No OPEN rating is live yet, so every rating carries ``demonstration: true``
    and can change. Limited per Account (30 a minute and 300 a day by default);
    past that the answer is 429 with a Retry-After header. Not stored by
    clients: the answer is sent with Cache-Control: no-store.
    """
    page = ranking_page(
        query.rating_format,
        query.area(),
        offset=query.offset,
        limit=query.page_size(),
        depth=settings.RANKING_DEPTH,
        minimum=settings.RANKING_AREA_MINIMUM,
    )
    return ranking_out(query, page)


@status_router.get(
    "/ratings",
    response=RatingStatusOut,
    auth=None,
    throttle=ClientIPThrottle("status_ratings"),
    operation_id="status_ratings",
)
@decorate_view(never_cache)
def status_ratings(request: HttpRequest) -> RatingStatusOut:
    """Whether ratings are keeping up with confirmed matches.

    Public, for the status page. ``delayed`` means the oldest confirmed
    match or ledger change not yet in ratings has waited longer than the
    threshold. A quiet period with nothing waiting is ``ok``. Holds times,
    an age, and versions only: no rating and no player, match, club, or
    event code. The versions are the rating spec version and the version
    of the installed rating engine.
    """
    freshness = rating_freshness()
    return RatingStatusOut(
        status=freshness.status,
        last_rating_update_at=freshness.last_rating_update_at,
        oldest_pending_age_seconds=freshness.oldest_pending_age_seconds,
        spec_version=freshness.spec_version,
        engine_version=freshness.engine_version,
        last_replay_as_of=freshness.last_replay_as_of,
        last_replay_config_version=freshness.last_replay_config_version,
    )


# The match prediction (#261, ADR 0146) and the score simulation (#736, ADR
# 0160), mounted at /api/v1/me/.


@me_router.get(
    "/match-prediction",
    response={200: MatchPredictionOut, 404: ErrorResponse, 503: ErrorResponse},
    operation_id="get_match_prediction",
)
@decorate_view(never_cache)
def get_match_prediction(
    request: HttpRequest, query: Query[MatchPredictionQuery]
) -> MatchPredictionOut:
    """Your team's chance to win a match, from the players' current ratings.

    Send your team in team (your own OPEN Code included) and the other
    team in opponents: one code each for singles, two each for doubles.
    Doubles uses each player's overall doubles rating; mixed, men's, and
    women's doubles have no prediction. Side-out scoring only: no rally
    parameters are published yet. Games to 11, 15, or 21, won by 1 or 2,
    best of 1, 3, or 5.

    The answer is an estimate from ratings that are not final, not a promise:
    win_percent is a whole percent from 1 to 99. Each player comes with their
    rating and its reliability, the same as the rating lookup shows. Ratings are
    provisional between replays, and provisional is true when any rating used
    is. Singles odds have not been checked on singles matches yet.

    A malformed or unknown code, and a player whose Account is inactive or
    deleted, get the same 404, which names no code. A wrong team size, a
    repeated player, or a team without your own player gets 422. A player
    with no rating in the format gives no percent and is listed in
    unrated. While ratings are being recalculated after an engine change,
    the answer is 503: try again later. Nothing about the request is
    stored. Not stored by clients: the answer is sent with Cache-Control:
    no-store.
    """
    try:
        return predict_match(request_account(request), query)
    except PredictionRefused as refused:
        raise _refused(
            ("query", refused.field), refused.code, refused.message
        ) from None
    except PredictionNotFound:
        raise Http404 from None
    except PredictionUnavailable:
        raise HttpError(503, PREDICTION_UNAVAILABLE_MESSAGE) from None


@me_router.get(
    "/rating-simulation",
    response={200: RatingSimulationOut, 404: ErrorResponse, 503: ErrorResponse},
    operation_id="get_rating_simulation",
    throttle=RatingSimulationThrottle("rating-simulation"),
)
@decorate_view(never_cache)
def get_rating_simulation(
    request: HttpRequest, query: Query[RatingSimulationQuery]
) -> RatingSimulationOut:
    """What a finished score would do to your own rating.

    Send your team in team (your own OPEN Code included), the other team in
    opponents, the kind of match in match_type, and the score of each game in
    games, your team's points first: games=11-7. Repeat games for a match of
    several games. The games must finish the match under the rules for a
    recorded match. Side-out scoring only, games to 11, 15, or 21, won by 1
    or 2, best of 1, 3, or 5, with no score cap.

    change is your own change alone. From parameter set v2 on, it is the
    difference between your ratings before and after as they are shown, at two
    decimals. Under v1 it is the rating engine's own change. No other
    player's change is returned. A rating follows the share of points a team
    wins, so a win can lower it: explanation then says why. A self-reported
    match is taken as confirmed by both teams, and one the engine would no
    longer count, because the same two teams reported several already, has no
    change. Singles changes have not been checked on singles matches yet.

    The answer is an estimate from ratings that are not final, not a promise.
    The real change can differ: any match rated first changes the starting
    point, and a later recalculation can too. provisional is true when any
    rating used is.

    A malformed or unknown code, and a player whose Account is inactive or
    deleted, get the same 404, which names no code. A wrong team size, a
    repeated player, a team without your own player, or a score that is not
    finished or not possible gets 422. A player with no rating in the format
    gives no change and is listed in unrated. The answer is 503 while ratings
    are being recalculated after an engine change, and when another score is
    being tried at the same moment: try again shortly. The limit on requests
    is lower than for other operations. Nothing about the request is stored.
    Not stored by clients: the answer is sent with Cache-Control: no-store.
    """
    try:
        return simulate_score(request_account(request), query)
    except PredictionRefused as refused:
        raise _refused(
            ("query", refused.field), refused.code, refused.message
        ) from None
    except MatchValidationError as invalid:
        # Fixed text only: never a submitted value.
        raise NinjaValidationError(
            [
                {
                    "loc": ("query", issue.field),
                    "type": issue.code,
                    "msg": issue.message,
                }
                for issue in invalid.issues
            ]
        ) from None
    except PredictionNotFound:
        raise Http404 from None
    except SimulationUnavailable:
        raise HttpError(503, SIMULATION_UNAVAILABLE_MESSAGE) from None


# Partner rating reads (#83), mounted at /api/v1/partner/.

_PARTNER_RATINGS_AUTH = PartnerAuth(scopes=[Scope.RATINGS_READ])

_PLAYER_DESCRIPTION = (
    "A player's OPEN Code. Repeat it to look up several players: up to "
    f"{PARTNER_RATINGS_MAX} `player` and `platform_player_id` values in "
    "total, repeats counted. Any case, spaces, and hyphens are accepted."
)
_PLATFORM_PLAYER_ID_DESCRIPTION = (
    "One of your own platform player IDs, linked to an OPEN player by the "
    "player through Log in with OPEN, or by the organizer you name in "
    "`organizer` (a link the player's own replaced never counts). Repeat it "
    "to look up several "
    f"players: up to {PARTNER_RATINGS_MAX} `player` and `platform_player_id` "
    "values in total, repeats counted."
)
_ORGANIZER_DESCRIPTION = (
    "The OPEN Code of the organizer whose links your platform player IDs "
    "use. It must own or have granted your application. Required with "
    "`platform_player_id`. It is checked whenever it is sent, also in a "
    "request with OPEN Codes only."
)
_PLAYER_QUERY = QueryParam(None, description=_PLAYER_DESCRIPTION)
_PLATFORM_PLAYER_ID_QUERY = QueryParam(
    None, description=_PLATFORM_PLAYER_ID_DESCRIPTION
)
_ORGANIZER_QUERY = QueryParam(None, description=_ORGANIZER_DESCRIPTION)
_INCLUDE_PEAKS_QUERY = QueryParam(False, description=LOOKUP_INCLUDE_PEAKS)


def _refused(loc: tuple[str, ...], code: str, message: str) -> NinjaValidationError:
    return NinjaValidationError([{"loc": loc, "type": code, "msg": message}])


def _lookup(
    request: HttpRequest,
    *,
    codes: list[str],
    platform_ids: list[str],
    organizer: str | None,
    include_peaks: bool,
    source: str,
) -> PartnerRatingsOut:
    """The batch lookup both operations share, its refusals located under
    ``source`` (``query`` or ``body``).

    The count, then a missing organizer, then an organizer that does not
    act for the application: each a fixed-text 422 decided from the
    request and that Organizer alone, before any Player or link is read.
    """
    problem = partner_ratings_count_problem(len(codes) + len(platform_ids))
    if problem is not None:
        raise _refused((source,), *problem)
    if platform_ids and organizer is None:
        raise _refused(
            (source, "organizer"),
            "missing",
            PARTNER_RATINGS_ORGANIZER_MISSING_MESSAGE,
        )
    application = partner_application(request)
    organizer_id = None
    if organizer is not None:
        found = acting_organizer(application, organizer)
        if found is None:
            raise _refused(
                (source, "organizer"), "invalid", PARTNER_RATINGS_ORGANIZER_MESSAGE
            )
        organizer_id = found.pk
    return partner_ratings(
        application,
        codes=codes,
        platform_player_ids=platform_ids,
        organizer_id=organizer_id,
        include_peaks=include_peaks,
    )


@partner_router.get(
    "/ratings",
    response={200: PartnerRatingsOut},
    auth=_PARTNER_RATINGS_AUTH,
    throttle=partner_throttle,
    operation_id="lookup_partner_ratings",
)
def lookup_partner_ratings(
    request: HttpRequest,
    player: list[str] | None = _PLAYER_QUERY,
    platform_player_id: list[PlatformPlayerId] | None = _PLATFORM_PLAYER_ID_QUERY,
    organizer: str | None = _ORGANIZER_QUERY,
    include_peaks: bool = _INCLUDE_PEAKS_QUERY,
) -> PartnerRatingsOut:
    """Current OPEN ratings for up to 100 players in one request.

    Name players by OPEN Code (`player`), by your own platform player IDs
    (`platform_player_id`, with the `organizer` whose links they use), or
    both, up to 100 values in total, repeats counted. The answer has one
    result per value, in the order sent: every `player` first, then every
    `platform_player_id`. A player OPEN does not share with partners is
    listed as not found, exactly like an unknown player, without saying why.
    Each rating comes with its reliability: the OPEN standard requires any
    app that shows an OPEN rating to show its reliability next to it. While no
    OPEN rating is live, label it "Pilot rating". Do not show players the word
    "provisional": for a rating that is not established, the reliability level
    already says so. Confirmed self-reported matches count, but less than
    matches from an organized event. Reliability for a player with only
    self-reported matches stays below 60, however many they play: 60 or more
    needs at least 3 matches from a tournament, a league, or verified rec play
    in the same rating format. A value stored before this rule started can show
    more. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change. Only the singles and doubles
    ratings are shown, the two official OPEN ratings: a mixed, men's, or
    women's doubles category stat would name the player's gender division.

    With `include_peaks`, each found player also has `peak_ratings`: their
    highest singles and doubles ratings, each with its own reliability. Only
    matches after which the player's reliability was `minimum_reliability` or
    more count. No peak means not enough reliable matches yet, not a low rating.
    Matches since the last replay are not in yet, so look at the current rating
    and its reliability. `window_peak` is from the
    matches they played in the last `window_days` days. Use it to check which
    division a player may enter; OPEN does not decide that. Look at the current
    rating in `ratings` too: a new match can take up to about a week to count in
    a peak, so a rating that just went up can be higher than the peak until
    then. A match that a player disputes, or that is held as a possible
    duplicate, does not count while that is open, and never again if it ends
    voided. Later matches can then fall below the minimum too. So a peak can go
    down. No date of a peak is given, and a player not found has no peaks.

    A 422 refuses no values, more than 100, platform player IDs without
    an organizer, and an organizer that is unknown or does not own or
    grant your application. The organizer is checked whenever it is sent,
    also in a request with OPEN Codes only. These refusals never depend
    on the players.

    The request line (method, path, query, and version) must fit in
    8190 bytes, OPEN's server limit, or the server answers 414 before
    the lookup runs. That fits 100 OPEN Codes, or, with `organizer`, 100
    platform player IDs of up to 61 characters that need no percent
    encoding, with `include_peaks=true` or without it. Longer IDs, or IDs
    with characters that must be percent encoded, fit fewer. Send them with
    `POST /api/v1/partner/ratings/lookup` instead: the same lookup, with
    the values in a JSON body.
    """
    return _lookup(
        request,
        codes=player or [],
        platform_ids=platform_player_id or [],
        organizer=organizer,
        include_peaks=include_peaks,
        source="query",
    )


@partner_router.post(
    "/ratings/lookup",
    response={200: PartnerRatingsOut},
    auth=_PARTNER_RATINGS_AUTH,
    throttle=partner_throttle,
    operation_id="lookup_partner_ratings_by_body",
)
def lookup_partner_ratings_by_body(
    request: HttpRequest, payload: PartnerRatingsLookupIn | None = None
) -> PartnerRatingsOut:
    """Current OPEN ratings for up to 100 players, with the values in a
    JSON body.

    The same lookup as `GET /api/v1/partner/ratings`, for values that do not
    fit in a request line, such as long platform player IDs. It only reads:
    it changes nothing. Name players by OPEN Code (`player`), by your own
    platform player IDs (`platform_player_id`, with the `organizer` whose
    links they use), or both, up to 100 values in total, repeats counted.
    The answer has one result per value, in the order sent: every `player`
    first, then every `platform_player_id`. A player OPEN does not share
    with partners is listed as not found, exactly like an unknown player,
    without saying why. Each rating comes with its reliability: the OPEN
    standard requires any app that shows an OPEN rating to show its
    reliability next to it. While no OPEN rating is live, label it "Pilot
    rating". Do not show players the word "provisional": for a rating that is
    not established, the reliability level already says so. Confirmed
    self-reported matches count, but less than matches from an organized event.
    Reliability for a player with only self-reported matches stays below 60,
    however many they play: 60 or more needs at least 3 matches from a
    tournament, a league, or verified rec play in the same rating format. A
    value stored before this rule started can show more. No OPEN rating is live
    yet, so every rating carries ``demonstration: true`` and can change. Only
    the singles and doubles ratings are shown, the two official OPEN ratings: a
    mixed, men's, or women's doubles category stat would name the player's
    gender division.

    With `include_peaks`, each found player also has `peak_ratings`: their
    highest singles and doubles ratings, each with its own reliability. Only
    matches after which the player's reliability was `minimum_reliability` or
    more count. No peak means not enough reliable matches yet, not a low rating.
    Matches since the last replay are not in yet, so look at the current rating
    and its reliability. `window_peak` is from the
    matches they played in the last `window_days` days. Use it to check which
    division a player may enter; OPEN does not decide that. Look at the current
    rating in `ratings` too: a new match can take up to about a week to count in
    a peak, so a rating that just went up can be higher than the peak until
    then. A match that a player disputes, or that is held as a possible
    duplicate, does not count while that is open, and never again if it ends
    voided. Later matches can then fall below the minimum too. So a peak can go
    down. No date of a peak is given, and a player not found has no peaks.

    A 422 refuses no values, more than 100 (before any value is read),
    platform player IDs without an organizer, and an organizer that is
    unknown or does not own or grant your application. The organizer is
    checked whenever it is sent, also with OPEN Codes only. These
    refusals never depend on the players.
    """
    # An empty body names no value: the same refusal as ``{}``.
    return _lookup(
        request,
        codes=payload.player if payload else [],
        platform_ids=payload.platform_player_id if payload else [],
        organizer=payload.organizer if payload else None,
        include_peaks=payload.include_peaks if payload else False,
        source="body",
    )


def _partner_player(code: str) -> Player:
    """The Player ``code`` names, loaded for the partner sharing rule."""
    player: Player = get_by_public_code(partner_players(), code)
    return player


@partner_router.get(
    "/players/{code}/ratings",
    response={200: PlayerRatingsOut, 404: ErrorResponse},
    auth=_PARTNER_RATINGS_AUTH,
    throttle=partner_throttle,
    operation_id="get_partner_player_ratings",
)
def get_partner_player_ratings(
    request: HttpRequest, code: PlayerCode
) -> PlayerRatingsOut:
    """One player's current OPEN ratings, one per rating format they have.

    Each rating comes with its reliability: the OPEN standard requires any
    app that shows an OPEN rating to show its reliability next to it. While no
    OPEN rating is live, label it "Pilot rating". Do not show players the word
    "provisional": for a rating that is not established, the reliability level
    already says so. Confirmed self-reported matches count, but less than
    matches from an organized event. Reliability for a player with only
    self-reported matches stays below 60, however many they play: 60 or more
    needs at least 3 matches from a tournament, a league, or verified rec play
    in the same rating format. A value stored before this rule started can show
    more. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change. Only the singles and doubles
    ratings are shown, the two official OPEN ratings: a mixed, men's, or
    women's doubles category stat would name the player's gender division. A
    player OPEN does not share with partners gets the same 404 as an unknown or
    malformed code. A player aged 13 to 17 is shown like an adult.
    """
    player = _partner_player(code)
    if not ratings_shared_with_partners(player):
        raise Http404
    states = RatingState.objects.filter(
        player=player, rating_format__in=SHARED_KEYS
    ).order_by("rating_format")
    return PlayerRatingsOut(
        code=player.public_code,
        profile_url=f"{settings.OPEN_PUBLIC_PROFILE_URL}{player.public_code}",
        demonstration=DEMONSTRATION_RATINGS,
        ratings={
            RatingFormat(state.rating_format): rating_out(state, own=False)
            for state in states
        },
    )


@partner_router.get(
    "/players/{code}/rating-history",
    response={200: list[PartnerRatingHistoryItemOut], 404: ErrorResponse},
    auth=_PARTNER_RATINGS_AUTH,
    throttle=partner_throttle,
    operation_id="list_partner_player_rating_history",
)
@paginate(PartnerRatingHistoryPagination)
def list_partner_player_rating_history(
    request: HttpRequest, code: PlayerCode
) -> QuerySet[RatingHistory]:
    """Every change to one player's singles and doubles ratings, newest
    first.

    Each change comes with its reliability: the OPEN standard requires any
    app that shows an OPEN rating to show its reliability next to it. While no
    OPEN rating is live, label it "Pilot rating". Do not show players the word
    "provisional": for a rating that is not established, the reliability level
    already says so. Confirmed self-reported matches count, but less than
    matches from an organized event. Reliability for a player with only
    self-reported matches stays below 60, however many they play: 60 or more
    needs at least 3 matches from a tournament, a league, or verified rec play
    in the same rating format. A value stored before this rule started can show
    more. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change. No item names a match; a live
    update shows the change it made in `delta`. A player OPEN does not share
    with partners gets the same 404 as an unknown or malformed code. A player
    aged 13 to 17 is shown like an adult.
    """
    player = _partner_player(code)
    if not rating_history_shared_with_partners(player):
        raise Http404
    return with_rating_before(
        RatingHistory.objects.filter(player=player, rating_format__in=SHARED_KEYS)
    ).order_by("-created_at", "-id")
