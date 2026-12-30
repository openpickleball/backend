"""Insights at /api/v1/me/insights/ (issue #726) and /api/v1/insights/ (#724).

No partner may ask. Every operation needs sign-in (``account_auth``) and
shares the per-Account throttle (``account_throttle``, ADR 0030).

``me_router`` holds the personal insights, about the signed-in Account's
own Player only: no parameter names a player.

The activity calendar (``get_my_activity``) gives the counted matches on
each day played, as plain counts with no rating. An Account with no
Player gets an empty list, like one that has not played.

The summary (``get_my_insights``, #725) gives the counted matches in one
format with their close games, comebacks and deciding games (#784), points,
streaks, and variety of play, as plain counts with no rating. Each part says
whether it is empty, sparse (under its minimum, plain counts only), or ready.

The season recap (``get_my_season_recap``, #737) gives one calendar year
of counted matches, singles and doubles together, as plain counts, with
the shown singles and doubles ratings before and after the year. The most
frequent partner is a number of matches, never named.

The month recap (``get_my_month_recap``, #782) gives the same for one
calendar month. The event recap (``get_my_event_recap``, #782) gives the
same counts for the matches of one Event, with no rating. An Event the
player has no counted match in gets the 404 of one that does not exist.

The milestones (``get_my_milestones``, #785) give the steps the counted
matches reached, singles and doubles together, each with its date, and the
next step of each kind, as plain counts with no rating. No partner or
opponent is named.

The frequent opponents (``get_my_frequent_opponents``, #783) give the
player's record against each opponent they met most, with the opponent's
OPEN Code and display name. Those whose Account is inactive are merged
into one item with no code.

The highlights (``get_my_highlights``, #731) give the player's upsets, best
wins, and results by rating gap in one format, from the chances and ratings
the engine stored for each match. A match with a player whose Account is
inactive is only counted as left out. The frequent opponents and the
highlights are the only personal insights that name other players.

The match map (``get_my_match_map``, #786) gives the newest matches in one
format, each with the opposing team's shown rating just before it (ADR
0170), for a chart. It leaves out the same matches as the highlights,
and names nobody.

The group standing (``get_my_group_standing``, #738, ADR 0168) says where the
player's rating stands in their age group and in their division, in three
wide answers. It compares the player's own rating with the last monthly
community charts, and reads no other player. Only the player gets it.

``router`` holds what is the same for everyone. The prediction results
(``get_prediction_results``) are a fixed table copied from the published
evaluation (``apps.insights.published_predictions``), and beside it the last
release of the live predictions and the upset rate in OPEN's own matches
(#735, ADR 0164). The community charts (``get_community_insights``,
#722, #723, #733, ADR 0153) are the last weekly release of how the ratings
are spread and of rounded match counts, and the last monthly release of the
ratings by age and by division, over all of OPEN. They are read from the
stored releases and never from a rating, a player, or a match.
"""

from typing import Annotated

from django.http import Http404, HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Query, Router
from ninja.decorators import decorate_view
from ninja.errors import ValidationError as NinjaValidationError

from apps.insights import published_predictions
from apps.insights.community import community_insights, own_prediction_results
from apps.insights.group_standing import group_standings
from apps.insights.highlights import highlights
from apps.insights.match_map import match_map
from apps.insights.milestones import milestones
from apps.insights.opponents import frequent_opponents
from apps.insights.personal import (
    insights_summary,
    matches_per_day,
)
from apps.insights.recap import event_recap, month_recap, season_recap
from apps.insights.schemas import (
    ActivityDayOut,
    ActivityOut,
    ActivityQuery,
    CommunityInsightsOut,
    EventRecapOut,
    FrequentOpponentsOut,
    GroupStandingQuery,
    GroupStandingsOut,
    HighlightsOut,
    HighlightsQuery,
    InsightsSummaryOut,
    MatchMapOut,
    MatchMapQuery,
    MilestonesOut,
    MonthRecapOut,
    MonthRecapQuery,
    PredictionGroupOut,
    PredictionResultsOut,
    RecapQuery,
    SeasonRecapOut,
    SummaryQuery,
    event_recap_out,
    frequent_opponents_out,
    group_standings_out,
    highlights_out,
    match_map_out,
    month_recap_out,
    season_recap_out,
)
from apps.matches.api import request_account
from apps.matches.played_range import ActivityRangeRefused, activity_range
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from apps.ratings.schemas import DEMONSTRATION_RATINGS
from config.api_errors import ErrorResponse
from config.auth import account_auth
from config.throttling import account_throttle

EventCode = Annotated[str, PublicCodePath(CodeType.EVENT)]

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
    """Your matches in one format, with close games, comebacks, streaks, and more.

    Counts your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out everywhere. Doubles counts every
    doubles match, mixed, men's, and women's included. Matches are listed
    in the order played (date, then time, then sequence), each with its
    result and points.

    A close game is one won by 1 or 2 points. A comeback is a best of 3 or
    5 match your team won after losing game 1. A deciding game is game 3 of
    a best of 3, or game 5 of a best of 5, when both teams had won as many
    games before it. A best of 1 match counts in neither. Streaks are runs
    of wins or losses in the order played; a match that is neither ends a run.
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
    after the year are the ratings stored then, as they are shown, each with
    its reliability, and none is
    final yet. OPEN works out no difference between them. A format is left out
    when OPEN has no stored rating for that time that still matches your
    matches.

    It covers your own matches only, and is empty when you have no player
    yet. Not stored by clients: the answer is sent with Cache-Control:
    no-store.
    """
    return season_recap_out(season_recap(request_account(request), query.year))


@me_router.get(
    "/insights/recap/month", response=MonthRecapOut, operation_id="get_my_month_recap"
)
@decorate_view(never_cache)
def get_my_month_recap(
    request: HttpRequest, query: Query[MonthRecapQuery]
) -> MonthRecapOut:
    """One calendar month of your matches, with your ratings before and after.

    Counts your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out everywhere. Singles and doubles count
    together. The month goes by the date played as recorded with the match,
    and the month now under way is answered with what there is so far.

    A close game is one won by 1 or 2 points. partner is how many doubles
    matches you played with your most frequent partner: a number only, the
    partner is never named.

    The state is empty, sparse (under 3 matches: plain counts, no ratings),
    or ready, with how many more matches it needs. The ratings before and
    after the month are the ratings stored then, as they are shown, each with
    its reliability, and none is
    final yet. OPEN works out no difference between them. A format is left out
    when OPEN has no stored rating for that time that still matches your
    matches.

    It covers your own matches only, and is empty when you have no player
    yet. Not stored by clients: the answer is sent with Cache-Control:
    no-store.
    """
    return month_recap_out(
        month_recap(request_account(request), query.year, query.month)
    )


@me_router.get(
    "/insights/recap/events/{code}",
    response={200: EventRecapOut, 404: ErrorResponse},
    operation_id="get_my_event_recap",
)
@decorate_view(never_cache)
def get_my_event_recap(request: HttpRequest, code: EventCode) -> EventRecapOut:
    """Your matches of one event, with your best run, close games, and more.

    code is the event's OPEN Code, as in the event of a match on your match
    list. Counts your matches recorded with the event that count toward
    ratings, whatever their dates: a pending, disputed, held, or voided
    match is left out everywhere. Singles and doubles count together. An
    event still under way is answered with what there is so far.

    A close game is one won by 1 or 2 points. partner is how many doubles
    matches you played with your most frequent partner: a number only, the
    partner is never named.

    The state is sparse (under 2 matches) or ready, with how many more
    matches it needs. No rating is read or worked out.

    It covers your own matches only. You get 404 when you have no match
    that counts in the event, and the same 404 when there is no such event
    or you have no player yet. Not stored by clients: the answer is sent
    with Cache-Control: no-store.
    """
    found = event_recap(request_account(request), code)
    if found is None:
        raise Http404
    return event_recap_out(found)


@me_router.get(
    "/insights/milestones", response=MilestonesOut, operation_id="get_my_milestones"
)
@decorate_view(never_cache)
def get_my_milestones(request: HttpRequest) -> MilestonesOut:
    """The milestones you reached in your matches, and the next ones.

    Counts your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out everywhere. Singles and doubles count
    together. There are milestones for matches played, wins in a row
    (win_streak), different partners, and different opponents.

    Each milestone you reached has the date played of the match that
    reached it. They are worked out anew each time and never stored. When a
    match one rested on stops counting, the milestone goes away, or its
    date moves to the later match that reaches it now.

    A run is wins in a row in the order played (date, then time, then
    sequence). A match that is not a win ends it. A run you reached stays
    after it ends. upcoming has the next milestone of each kind, closest
    first. For win_streak its count is the run you are on now, and 0 when
    your newest match is not a win.

    It covers your own matches only, and no other player is named. It is
    empty when you have no match that counts or no player yet, and ready
    from your first match. No rating is read or worked out. Not stored by
    clients: the answer is sent with Cache-Control: no-store.
    """
    return MilestonesOut.from_orm(milestones(request_account(request)))


@me_router.get(
    "/insights/opponents",
    response=FrequentOpponentsOut,
    operation_id="get_my_frequent_opponents",
)
@decorate_view(never_cache)
def get_my_frequent_opponents(request: HttpRequest) -> FrequentOpponentsOut:
    """The opponents you met most, with your record against each.

    Counts your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out everywhere. A match you played as
    partners is not a meeting. Each opponent has your matches, wins, and
    losses overall, in singles, and in doubles, and the date you last met.
    The numbers are the ones get_player_head_to_head gives for the two of
    you. Every doubles match counts under doubles, and the answer does not
    say which kind of doubles it was.

    An opponent is listed from 3 matches, singles and doubles together, and
    at most 10 are named. The order is most matches first, then the one met
    last. It says nothing about who won more.

    You played in every match counted, so you see an opponent whatever
    their settings, as in your match list. Opponents whose Account is
    inactive or deleted have no name or code of their own. They are merged
    into one item with a null code, last, from 3 matches against all of
    them together. That item has no date.

    The state is empty with no match to count, sparse until one opponent is
    listed, or ready. It is also empty when your only matches are 1 or 2
    against opponents whose Account is inactive or deleted, and when you
    have no player yet. No rating is read or worked out. Not stored by
    clients: the answer is sent with Cache-Control: no-store.
    """
    return frequent_opponents_out(frequent_opponents(request_account(request)))


@me_router.get(
    "/insights/highlights",
    response=HighlightsOut,
    operation_id="get_my_highlights",
)
@decorate_view(never_cache)
def get_my_highlights(
    request: HttpRequest, query: Query[HighlightsQuery]
) -> HighlightsOut:
    """Your upsets, best wins, and results by rating gap, in one format.

    Covers all your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out everywhere. The answer does not say
    which kind of doubles a match was.

    An upset is a match won by a team with under a 40 percent chance, for
    you (won) or against you (lost). Best wins are your wins against the
    highest rated teams. rating_gaps sorts your matches into five fixed
    groups by the other team's rating minus yours, with your wins and losses
    in each. The groups and the chances use the ratings OPEN calculates with.
    opponent_rating is the rating as it is shown. From parameter set v2 on,
    the two can differ when a player's rating is below 2.5, so the gap
    between shown ratings can be another one than the group's.

    Every chance and rating is from just before the match. Every
    recalculation works them out again, so they can change for a past match.
    A value marked provisional has not been through one yet. No OPEN rating is live yet, so label these as not
    final, and show opponent_reliability with opponent_rating.

    matches_left_out counts the matches that are in no part: one whose
    values are not worked out yet, one the engine did not count, or one with
    a player whose Account is inactive. It never says which. Before the first
    recalculation, every match can be in it.

    It covers your own matches only, and every part is empty when you have
    no player yet. Not stored by clients: the answer is sent with
    Cache-Control: no-store.
    """
    return highlights_out(highlights(request_account(request), query.format))


@me_router.get(
    "/insights/match-map",
    response=MatchMapOut,
    operation_id="get_my_match_map",
)
@decorate_view(never_cache)
def get_my_match_map(request: HttpRequest, query: Query[MatchMapQuery]) -> MatchMapOut:
    """Your matches by the other team's rating at the time, in one format.

    For a chart with a dot for each match: when it was played, how the other
    team was rated just before it, and whether you won. Your own ratings are
    not in it: for a line of those, use list_player_rating_history, whose
    changes are dated by when they were recorded, not by the date played.

    Covers your matches that count toward ratings: a pending, disputed,
    held, or voided match is left out everywhere. The newest 200 are listed,
    in the order played, and older_matches_count says how many are older.
    There are no pages: list_my_matches has every match. The list is empty
    under 5 matches. The answer does not say which kind of doubles a match
    was, or who else played.

    Every rating is the one from just before the match, as it is shown, never
    a current one. Every recalculation works them out again, so they
    can change for a past match. A match marked provisional has not been
    through one yet. No OPEN rating is live yet, so label these as not final,
    and show opponent_reliability with opponent_rating.

    matches_left_out counts the matches that are never listed: one whose
    values are not worked out yet, one the engine did not count, or one with
    a player whose Account is inactive. It never says which. Before the first
    recalculation, every match can be in it.

    It covers your own matches only, and the list is empty when you have no
    player yet. Not stored by clients: the answer is sent with
    Cache-Control: no-store.
    """
    return match_map_out(match_map(request_account(request), query.format))


@me_router.get(
    "/insights/group-standing",
    response=GroupStandingsOut,
    operation_id="get_my_group_standing",
)
@decorate_view(never_cache)
def get_my_group_standing(
    request: HttpRequest, query: Query[GroupStandingQuery]
) -> GroupStandingsOut:
    """Where you stand in your age group and in your division, in one format.

    Compares your current rating with the monthly charts ratings_by_age and
    ratings_by_division of get_community_insights: top_25, top_50, or
    middle_or_below. There is no exact place, and no other number. The two
    are apart, and there is none for both together.

    Say "of the players counted" with it. The charts count only adults who
    appear in rankings, show that detail to other players, and have an
    established rating that is up to date. For middle_or_below, say "around or
    below the middle".

    You get a standing only while you are counted by the same rules, so
    leaving rankings or hiding the detail ends it at once. Otherwise reason
    says why there is none. Reasons about settings are facts: do not push a
    player to change one, and if you link to a setting, say what turning it
    on shows to others. For not_enough_players and unavailable, do not guess
    how many players are missing.

    The charts change once a month, so show released_on. No OPEN rating is
    live yet, so label this as not final.

    Only you can see it: it is not on your profile, and no partner gets it.
    With no player yet, both reasons are not_established. Not stored by
    clients: the answer is sent with Cache-Control: no-store.
    """
    return group_standings_out(
        group_standings(request_account(request), query.rating_format)
    )


@router.get(
    "/predictions",
    response=PredictionResultsOut,
    operation_id="get_prediction_results",
)
@decorate_view(never_cache)
def get_prediction_results(request: HttpRequest) -> PredictionResultsOut:
    """How often the engine's predictions came true: in the published
    evaluation, and in the matches recorded in OPEN.

    The same for everyone, and never about your matches. Chances and rates
    are fractions from 0 to 1. Keep the two apart, and never add or compare
    their numbers as one result: the engine settings differ.

    The evaluation is a fixed table from OPEN's published report, in groups
    and the fields about it. Each group holds the matches the engine gave a
    similar chance, with the mean chance it gave, how often that came true,
    and the 95% range of that rate. It covers doubles matches at one club,
    with engine settings tuned for the test that are not the ones OPEN uses
    now. Show the limits with it, and mark a small group: its win rate says
    little.

    live_predictions and upset_rate are OPEN's own results. They are made at
    most once a week, and only after at least 20 more matches, so they can be
    weeks old. Show released_on, the method, and the engine version with them.
    Each is in one of three states:

    - null: not available now, which can last for weeks. Say so, and do not show an empty chart.
    - sparse: too few matches yet. Show the progress toward the minimum.
    - published: show the groups. One with fewer than 20 matches has no
      rates: show "fewer than 20", never zero or a missing group. Counts are
      rounded down, so do not add them up: matches says how many the chart
      covers, at the least.

    Not stored by clients: the answer is sent with Cache-Control: no-store.
    """
    own = own_prediction_results()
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
        live_predictions=own.live_predictions,
        upset_rate=own.upset_rate,
    )


@router.get(
    "/community",
    response=CommunityInsightsOut,
    operation_id="get_community_insights",
)
@decorate_view(never_cache)
def get_community_insights(request: HttpRequest) -> CommunityInsightsOut:
    """Charts about OPEN as a whole: how players are rated, and matches played.

    The same for everyone signed in, and no chart names anybody.

    rating_spread comes twice, for singles and for doubles (rating_format),
    and counts players by rating in bands. Only players in the rankings with
    an established rating that is up to date count: a rating that changed
    since the last full recalculation is left out until the next one. A
    player leaves the chart by setting ranking_visibility to private, from
    the next release on. Players aged 13 to 17 are never in it. No OPEN rating
    is live yet, so label these as not final.

    A band holds its lower end, and the last one also holds 8.0. A band with
    too few players is merged with its neighbor, so bands can differ in width
    and change from one release to the next: read rating_from and rating_to.
    Use them to mark where the viewer's own rating falls. Compare the rating
    as the API gives it, before rounding it for display: a rating of 3.496
    is in 3.0 to 3.5, even when the app shows it as 3.50.

    ratings_by_age and ratings_by_division also come twice, and show how the
    players of each group are rated: the median and the middle half, rounded
    to 0.1, and a size range. They count the players of rating_spread who
    also show that detail and are 18 or older. A player leaves ratings_by_age
    by setting age_group_visibility to private, and ratings_by_division by
    setting gender_division_visibility to private, from the next release on.
    Setting ranking_visibility to private leaves both.

    Age is the age on January 1 of the year of released_on, so a birthday
    moves nobody during the year. Age bands with too few players are merged
    with a neighbor, so they can change from one release to the next.
    ratings_by_division shows both groups or neither. Show its note.

    A player who turns 18 can first be counted in ratings_by_division from
    the next release, and in ratings_by_age from the year after. Neither
    happens by itself: a player who joined at 13 to 17 starts with these
    settings private, and is counted only once they set ranking_visibility
    and the setting for that detail to signed_in.

    When one of these two is sparse, there is no progress. Say only that
    there is not enough data yet, and do not say which group is too small:
    the answer does not tell. A difference between groups does not mean that
    age or division causes it, so do not say that it does.

    The other charts count every match that counts toward ratings, singles
    and doubles together. matches_by_month covers 12 calendar months. The
    last one was not over on released_on, so mark it as so far. The other
    two match charts cover every match so far. Each match goes by the date
    played as recorded with it.

    Every count is rounded, and comes in one of two forms: at_least 30 means
    "30 or more", and fewer_than 10 means "fewer than 10", which can be
    none. Do not show it as zero, and do not add the counts up: the total
    would be wrong.

    ratings_by_age and ratings_by_division are made at most once a month, and
    the others at most once a week. They are never live, so a new match,
    rating, or setting shows up with the next release. A chart is sparse
    until OPEN has enough players or matches for it. A chart that is missing
    from the list has no release now, because none was made yet or because it
    was withdrawn: say that it is not available, not that there are too few
    players or matches. The list can be empty. Not stored by clients: the
    answer is sent with Cache-Control: no-store.
    """
    return community_insights()
