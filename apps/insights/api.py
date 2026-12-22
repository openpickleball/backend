"""Insights at /api/v1/me/insights/ (issue #726) and /api/v1/insights/ (#724).

No partner may ask. Every operation needs sign-in (``account_auth``) and
shares the per-Account throttle (``account_throttle``, ADR 0030).

``me_router`` holds the personal insights, about the signed-in Account's
own Player only: no parameter names a player.

The activity calendar (``get_my_activity``) gives the counted matches on
each day played, as plain counts with no rating. An Account with no
Player gets an empty list, like one that has not played.

The summary (``get_my_insights``, #725) gives the counted matches in one
format with their close games, points, streaks, and variety of play, as
plain counts with no rating. Each part says whether it is empty, sparse
(under its minimum, plain counts only), or ready.

The season recap (``get_my_season_recap``, #737) gives one calendar year
of counted matches, singles and doubles together, as plain counts, with
the stored singles and doubles ratings before and after the year. The most
frequent partner is a number of matches, never named.

``router`` holds what is the same for everyone. The prediction results
(``get_prediction_results``) are a fixed table copied from the published
evaluation (``apps.insights.published_predictions``), so the answer reads
no match and no player.
"""

from django.http import HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Query, Router
from ninja.decorators import decorate_view
from ninja.errors import ValidationError as NinjaValidationError

from apps.insights import published_predictions
from apps.insights.personal import (
    ActivityRangeRefused,
    activity_range,
    insights_summary,
    matches_per_day,
)
from apps.insights.recap import season_recap
from apps.insights.schemas import (
    ActivityDayOut,
    ActivityOut,
    ActivityQuery,
    InsightsSummaryOut,
    PredictionGroupOut,
    PredictionResultsOut,
    RecapQuery,
    SeasonRecapOut,
    SummaryQuery,
    season_recap_out,
)
from apps.matches.api import request_account
from apps.ratings.schemas import DEMONSTRATION_RATINGS
from config.auth import account_auth
from config.throttling import account_throttle

me_router = Router(tags=["insights"], auth=account_auth, throttle=account_throttle)
router = Router(tags=["insights"], auth=account_auth, throttle=account_throttle)


@me_router.get(
    "/insights/activity", response=ActivityOut, operation_id="get_my_activity"
)
@decorate_view(never_cache)
def get_my_activity(request: HttpRequest, query: Query[ActivityQuery]) -> ActivityOut:
    """How many matches you played on each day, for an activity calendar.

    Counts your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out. Singles and doubles count together.
    Each day is the date played as recorded with the match, with no time
    of day. Only days with a match are listed, oldest first, so the list
    is empty when you played none or have no player yet.

    Leave out both dates for the last year. A range is at most 366 days,
    both ends included. A longer one, or an end before its start, gets
    422. It covers your own matches only. Not stored by clients: the
    answer is sent with Cache-Control: no-store.
    """
    try:
        asked = activity_range(query.start_date, query.end_date)
    except ActivityRangeRefused as refused:
        raise NinjaValidationError(
            [
                {
                    "loc": ("query", refused.field),
                    "type": refused.code,
                    "msg": refused.message,
                }
            ]
        ) from None
    return ActivityOut(
        start_date=asked.start,
        end_date=asked.end,
        days=[
            ActivityDayOut(**day)
            for day in matches_per_day(request_account(request), asked.start, asked.end)
        ],
    )


@me_router.get(
    "/insights/summary", response=InsightsSummaryOut, operation_id="get_my_insights"
)
@decorate_view(never_cache)
def get_my_insights(
    request: HttpRequest, query: Query[SummaryQuery]
) -> InsightsSummaryOut:
    """Your matches in one format, with close games, points, streaks, and variety.

    Counts your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out everywhere. Doubles counts every
    doubles match, mixed, men's, and women's included. Matches are listed
    in the order played (date, then time, then sequence), each with its
    result and points.

    A close game is one won by 1 or 2 points. Streaks are runs of wins or
    losses in the order played; a match that is neither ends a run.
    Variety counts the different partners and opponents you played.

    Each part has a state: empty, sparse (under its minimum: show the
    plain counts only, and share is null), or ready, with how many more
    it needs. No rating is read or worked out. It covers your own
    matches only, and every part is empty when you have no player yet.
    Not stored by clients: the answer is sent with Cache-Control: no-store.
    """
    return InsightsSummaryOut.from_orm(
        insights_summary(request_account(request), query.format)
    )


@me_router.get(
    "/insights/recap", response=SeasonRecapOut, operation_id="get_my_season_recap"
)
@decorate_view(never_cache)
def get_my_season_recap(
    request: HttpRequest, query: Query[RecapQuery]
) -> SeasonRecapOut:
    """One calendar year of your matches, with your ratings before and after.

    Counts your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out everywhere. Singles and doubles count
    together. The year goes by the date played as recorded with the match,
    and the year now under way is answered with what there is so far.

    A close game is one won by 1 or 2 points. partner is how many doubles
    matches you played with your most frequent partner: a number only, the
    partner is never named.

    The state is empty, sparse (under 5 matches: plain counts, no ratings),
    or ready, with how many more matches it needs. The ratings before and
    after the year are stored demonstration ratings, each with its
    reliability. OPEN works out no difference between them. A format is
    left out when it was not rated in the year, or while its stored rating
    holds a match that no longer counts.

    It covers your own matches only, and is empty when you have no player
    yet. Not stored by clients: the answer is sent with Cache-Control:
    no-store.
    """
    return season_recap_out(season_recap(request_account(request), query.year))


@router.get(
    "/predictions",
    response=PredictionResultsOut,
    operation_id="get_prediction_results",
)
@decorate_view(never_cache)
def get_prediction_results(request: HttpRequest) -> PredictionResultsOut:
    """How often the engine's predictions came true in the published evaluation.

    A fixed table from OPEN's published evaluation report, the same for
    everyone. Each group holds the matches the engine gave a similar
    chance, with the mean chance it gave, how often that came true, and the
    95% range of that rate. Chances and rates are fractions from 0 to 1.

    It covers doubles matches at one club, with engine settings tuned for
    the test that are not the ones OPEN uses now. It is not about your
    matches or about matches recorded in OPEN. Show the limits with the
    results, and mark a small group: its win rate says little. Not stored
    by clients: the answer is sent with Cache-Control: no-store.
    """
    return PredictionResultsOut(
        demonstration=DEMONSTRATION_RATINGS,
        matches_count=published_predictions.MATCHES_COUNT,
        clubs_count=published_predictions.CLUBS_COUNT,
        format=published_predictions.FORMAT,
        production_configuration=published_predictions.PRODUCTION_CONFIGURATION,
        limits=list(published_predictions.LIMITS),
        report_url=published_predictions.REPORT_URL,
        method_url=published_predictions.METHOD_URL,
        small_group_matches=published_predictions.SMALL_GROUP_MATCHES,
        groups=[
            PredictionGroupOut.from_orm(group) for group in published_predictions.GROUPS
        ],
    )
