"""Schemas of the insights operations (``apps.insights.api``)."""

from datetime import date
from typing import Final, Literal, get_args

from ninja import Schema
from pydantic import Field

from apps.insights.disclosure import SizeRange
from apps.insights.group_standing import (
    GROUP_STANDING_MINIMUM,
    GroupStandings,
    NoStanding,
    Standing,
)
from apps.insights.highlights import (
    BEST_WINS_LIMIT,
    RATING_GAP_MINIMUM,
    UPSET_CHANCE,
    UPSETS_LIMIT,
    Highlights,
)
from apps.insights.match_map import (
    MATCH_MAP_LIMIT,
    MATCH_MAP_MINIMUM,
    MatchMap,
)
from apps.insights.milestones import MilestoneKind
from apps.insights.opponents import (
    FREQUENT_OPPONENTS_LIMIT,
    FREQUENT_OPPONENTS_MINIMUM,
    FrequentOpponents,
)
from apps.insights.personal import (
    CLOSE_GAME_MARGIN,
    MatchResult,
    ShownState,
)
from apps.insights.published_predictions import SMALL_GROUP_MATCHES
from apps.insights.recap import EventRecap, MonthRecap, SeasonRecap
from apps.matches.models import MatchFormat, OfficialRatingFormat
from apps.matches.played_range import ACTIVITY_MAX_DAYS
from apps.matches.schemas import ParticipantOut
from apps.ratings.own_matches import RatedMatch
from apps.ratings.schemas import (
    DEMONSTRATION_RATINGS,
    SHOWN_RATING,
    MonthRatingOut,
    RecordOut,
    YearRatingOut,
    month_rating_out,
    record_out,
    year_rating_out,
)


class ActivityQuery(Schema):
    """The dates to count matches on, both included."""

    start_date: date | None = Field(
        None,
        description="The first day to count. Left out, the range is the "
        f"{ACTIVITY_MAX_DAYS} days up to end_date.",
    )
    end_date: date | None = Field(
        None,
        description="The last day to count. Left out, it is the latest date "
        "it is now anywhere on Earth, which can be a day ahead of yours.",
    )


class ActivityDayOut(Schema):
    """One day you played, and how many matches."""

    played_on: date = Field(
        description="The date played, as recorded with the matches."
    )
    matches_played: int = Field(
        ge=1, description="Your matches that day that count toward ratings."
    )


class ActivityOut(Schema):
    """Your matches per day in a range of dates."""

    start_date: date = Field(description="The first day counted.")
    end_date: date = Field(description="The last day counted.")
    days: list[ActivityDayOut] = Field(
        description="The days you played, oldest first. A day with no match "
        "that counts is left out."
    )


class SummaryQuery(Schema):
    """The match format to sum up."""

    format: MatchFormat = Field(
        description="singles or doubles. Doubles counts every doubles match: "
        "mixed, men's, and women's included."
    )


_STATE = (
    "empty with nothing to show, sparse under the minimum (show the plain "
    "counts only), or ready at the minimum or above."
)
_MINIMUM = "How many it takes for the part to be ready."
_NEEDED = "How many more it takes to be ready: 0 once it is."


class SummaryMatchOut(Schema):
    """One of your matches that count toward ratings."""

    code: str = Field(description="The match's OPEN Code.")
    played_on: date = Field(description="The date played, as recorded.")
    result: MatchResult = Field(
        description="win when your team won more games, loss when it won fewer, "
        "neither when both won as many, or the match has no game."
    )
    points_won: int = Field(ge=0, description="Your team's points in the match.")
    points_lost: int = Field(ge=0, description="The other team's points.")


class CloseGamesOut(Schema):
    """Your close games: those won by 1 or 2 points."""

    state: ShownState = Field(description=f"Counts close games: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    won: int = Field(
        ge=0,
        description=f"Close games your team won, by {CLOSE_GAME_MARGIN} points "
        "or fewer.",
    )
    lost: int = Field(ge=0, description="Close games your team lost.")
    share: float | None = Field(
        ge=0,
        le=1,
        description="The close games you won, as a fraction from 0 to 1. Null "
        "unless the part is ready.",
    )


class ComebacksOut(Schema):
    """Your comebacks: matches your team won after losing game 1.

    Only a best of 3 or best of 5 match counts.
    """

    state: ShownState = Field(
        description=f"Counts matches in which your team lost game 1: {_STATE}"
    )
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    won: int = Field(
        ge=0,
        description="Best of 3 or 5 matches your team won after losing game 1.",
    )
    matches_count: int = Field(
        ge=0,
        description="All best of 3 or 5 matches in which your team lost game 1, "
        "whatever the result.",
    )
    share: float | None = Field(
        ge=0,
        le=1,
        description="won out of matches_count, as a fraction from 0 to 1. Null "
        "unless the part is ready.",
    )


class DecidingGamesOut(Schema):
    """Your deciding games: game 3 of a best of 3, or game 5 of a best of 5,
    when both teams had won as many games before it."""

    state: ShownState = Field(description=f"Counts deciding games: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    won: int = Field(ge=0, description="Deciding games your team won.")
    lost: int = Field(ge=0, description="Deciding games your team lost.")
    share: float | None = Field(
        ge=0,
        le=1,
        description="The deciding games you won, as a fraction from 0 to 1. Null "
        "unless the part is ready.",
    )


class PointsOut(Schema):
    """The points of your matches."""

    state: ShownState = Field(description=f"Counts matches: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    won: int = Field(ge=0, description="Your team's points over the matches.")
    lost: int = Field(ge=0, description="The other teams' points.")
    share: float | None = Field(
        ge=0,
        le=1,
        description="The points you won, as a fraction from 0 to 1. Null unless "
        "the part is ready and a point was played.",
    )


class StreaksOut(Schema):
    """Your runs of wins and losses, in the order played.

    A match that is neither a win nor a loss ends a run and starts none.
    """

    state: ShownState = Field(description=f"Counts matches: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    current_result: MatchResult | None = Field(
        description="The result of your newest run, win or loss. Null when your newest match "
        "is neither or you have none."
    )
    current_length: int = Field(
        ge=0, description="How many matches the newest run has, 0 with none."
    )
    best_win: int = Field(ge=0, description="Your longest run of wins.")


class VarietyOut(Schema):
    """How many different players you played with and against."""

    state: ShownState = Field(description=f"Counts matches: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    partners: int | None = Field(
        ge=0, description="Different partners. Null for singles."
    )
    opponents: int = Field(ge=0, description="Different opponents.")


class InsightsSummaryOut(Schema):
    """Your matches in one format, with close games, comebacks, deciding
    games, points, streaks, and variety of play. Plain counts only, no rating."""

    format: MatchFormat = Field(description="The match format summed up.")
    matches: list[SummaryMatchOut] = Field(
        description="Your matches that count toward ratings, in the order "
        "played: by date, then on one day those with no time first and the "
        "rest by time played, then by sequence."
    )
    close_games: CloseGamesOut
    comebacks: ComebacksOut
    deciding_games: DecidingGamesOut
    points: PointsOut
    streaks: StreaksOut
    variety: VarietyOut


class RecapQuery(Schema):
    """The calendar year to recap."""

    year: int = Field(
        ge=1, le=9999, description="The calendar year, by the date played."
    )


class RecapCloseGamesOut(Schema):
    """Your close games in the recap: those won by 1 or 2 points."""

    won: int = Field(ge=0, description="Close games your team won.")
    lost: int = Field(ge=0, description="Close games your team lost.")


class RecapPartnerOut(Schema):
    """How much you played with your most frequent partner, not named."""

    matches_together: int = Field(
        ge=1,
        description="Doubles matches with the partner you played most with. "
        "The partner is never named.",
    )
    doubles_matches: int = Field(
        ge=1, description="All your doubles matches in the recap."
    )


class SeasonRecapOut(Schema):
    """One calendar year of your matches, singles and doubles together, with
    your ratings before and after it."""

    year: int = Field(description="The calendar year summed up.")
    state: ShownState = Field(description=f"Counts matches: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    matches_played: int = Field(
        ge=0, description="Your matches of the year that count toward ratings."
    )
    days_played: int = Field(ge=0, description="Different days you played on.")
    best_win_streak: int = Field(
        ge=0,
        description="Your longest run of wins within the year, in the order "
        "played. A match that is neither a win nor a loss ends a run.",
    )
    close_games: RecapCloseGamesOut
    partner: RecapPartnerOut | None = Field(
        description="Your most frequent doubles partner, as numbers only. Null "
        "when you played no doubles in the year."
    )
    ratings: list[YearRatingOut] = Field(
        description="Your singles and doubles ratings before and after the "
        "year. A format is left out when OPEN has no stored rating for that "
        "time that still matches your matches. "
        "Empty unless state is ready."
    )


def season_recap_out(found: SeasonRecap) -> SeasonRecapOut:
    return SeasonRecapOut(
        year=found.year,
        state=found.state,
        minimum=found.minimum,
        needed=found.needed,
        matches_played=found.matches_played,
        days_played=found.days_played,
        best_win_streak=found.best_win_streak,
        close_games=RecapCloseGamesOut.from_orm(found.close_games),
        partner=(
            None if found.partner is None else RecapPartnerOut.from_orm(found.partner)
        ),
        ratings=[year_rating_out(rating) for rating in found.ratings],
    )


class MonthRecapQuery(Schema):
    """The calendar month to recap."""

    year: int = Field(
        ge=1, le=9999, description="The year of the month, by the date played."
    )
    month: int = Field(
        ge=1, le=12, description="The calendar month, from 1 (January) to 12."
    )


class MonthRecapOut(Schema):
    """One calendar month of your matches, singles and doubles together, with
    your ratings before and after it."""

    year: int = Field(description="The year of the month summed up.")
    month: int = Field(description="The month summed up, from 1 (January) to 12.")
    state: ShownState = Field(description=f"Counts matches: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    matches_played: int = Field(
        ge=0, description="Your matches of the month that count toward ratings."
    )
    days_played: int = Field(ge=0, description="Different days you played on.")
    best_win_streak: int = Field(
        ge=0,
        description="Your longest run of wins within the month, in the order "
        "played. A match that is neither a win nor a loss ends a run.",
    )
    close_games: RecapCloseGamesOut
    partner: RecapPartnerOut | None = Field(
        description="Your most frequent doubles partner, as numbers only. Null "
        "when you played no doubles in the month."
    )
    ratings: list[MonthRatingOut] = Field(
        description="Your singles and doubles ratings before and after the "
        "month. A format is left out when OPEN has no stored rating for that "
        "time that still matches your matches. "
        "Empty unless state is ready."
    )


def month_recap_out(found: MonthRecap) -> MonthRecapOut:
    return MonthRecapOut(
        year=found.year,
        month=found.month,
        state=found.state,
        minimum=found.minimum,
        needed=found.needed,
        matches_played=found.matches_played,
        days_played=found.days_played,
        best_win_streak=found.best_win_streak,
        close_games=RecapCloseGamesOut.from_orm(found.close_games),
        partner=(
            None if found.partner is None else RecapPartnerOut.from_orm(found.partner)
        ),
        ratings=[month_rating_out(rating) for rating in found.ratings],
    )


class RecapEventOut(Schema):
    """The event a recap is about."""

    code: str = Field(description="The event's OPEN Code.")
    name: str = Field(description="The event's name.")


class EventRecapOut(Schema):
    """Your matches of one event, singles and doubles together. Plain counts
    only, no rating."""

    event: RecapEventOut
    state: ShownState = Field(
        description="Counts matches: sparse (under its minimum) or ready. Never "
        "empty: an event with no match of yours that counts gets 404."
    )
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    matches_played: int = Field(
        ge=1, description="Your matches of the event that count toward ratings."
    )
    days_played: int = Field(ge=1, description="Different days you played on.")
    best_win_streak: int = Field(
        ge=0,
        description="Your longest run of wins within the event, in the order "
        "played. A match that is neither a win nor a loss ends a run.",
    )
    close_games: RecapCloseGamesOut
    partner: RecapPartnerOut | None = Field(
        description="Your most frequent doubles partner, as numbers only. Null "
        "when you played no doubles in the event."
    )


def event_recap_out(found: EventRecap) -> EventRecapOut:
    return EventRecapOut.from_orm(found)


_KIND = (
    "What the milestone counts: matches, win_streak (wins in a row), partners "
    "(different partners), or opponents (different opponents)."
)


class MilestoneOut(Schema):
    """A milestone you reached."""

    kind: MilestoneKind = Field(description=_KIND)
    target: int = Field(ge=1, description="The number you reached, such as 10.")
    reached_on: date = Field(
        description="The date played, as recorded, of the match that reached it."
    )


class UpcomingMilestoneOut(Schema):
    """The next milestone of one kind."""

    kind: MilestoneKind = Field(description=_KIND)
    target: int = Field(ge=1, description="The number to reach.")
    count: int = Field(
        ge=0,
        description="How many you have now. For win_streak, the run of wins you "
        "are on: 0 when your newest match is not a win.",
    )
    needed: int = Field(ge=1, description="How many more it takes to reach target.")


class MilestonesOut(Schema):
    """The milestones of your matches, singles and doubles together. Plain
    counts only, no rating."""

    state: ShownState = Field(description=f"Counts matches: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    reached: list[MilestoneOut] = Field(
        description="The milestones you reached, newest first by the match that "
        "reached them. Those of one match are in the order matches, win_streak, "
        "partners, opponents."
    )
    upcoming: list[UpcomingMilestoneOut] = Field(
        description="The next milestone of each kind, the one that needs the "
        "fewest more first. A kind is left out once you reached its last one. "
        "Empty when you have no match."
    )


class FrequentOpponentOut(Schema):
    """Your record against one opponent, from your side."""

    opponent: ParticipantOut = Field(
        description="The opponent. Every opponent whose Account is inactive is "
        "merged into one item with a null code, listed last. It is named "
        '"Deleted player" when all of those accounts were deleted, else '
        '"Inactive player".'
    )
    last_met_on: date | None = Field(
        description="The date played, as recorded, of your newest match against "
        "them. Null for the item with a null code, which can cover several "
        "players."
    )
    overall: RecordOut = Field(description="Every counted match against them.")
    singles: RecordOut = Field(description="Your counted singles matches against them.")
    doubles: RecordOut = Field(
        description="Your counted doubles matches against them, of every kind together."
    )


class FrequentOpponentsOut(Schema):
    """The opponents you met most, singles and doubles together. Plain counts
    only, no rating."""

    state: ShownState = Field(
        description="Counts matches against the opponent you met most: empty "
        "(none), sparse (nobody has reached minimum, so opponents is empty), or "
        "ready. Matches against players whose Account is inactive count only "
        "once their item is listed."
    )
    minimum: int = Field(
        description="How many matches against an opponent it takes to list them."
    )
    needed: int = Field(
        ge=0,
        description="How many more matches against the opponent you met most it "
        "takes to be ready. 0 when ready.",
    )
    opponents: list[FrequentOpponentOut] = Field(
        description=f"The opponents you met at least {FREQUENT_OPPONENTS_MINIMUM} "
        f"times, at most {FREQUENT_OPPONENTS_LIMIT} by name: most matches first, "
        "then the one met last, then by OPEN Code. The item with a null code "
        "comes last, on top of that limit. In it, a match with two such "
        "opponents counts once."
    )


def frequent_opponents_out(found: FrequentOpponents) -> FrequentOpponentsOut:
    return FrequentOpponentsOut(
        state=found.state,
        minimum=found.minimum,
        needed=found.needed,
        opponents=[
            FrequentOpponentOut(
                opponent=ParticipantOut(code=item.code, display_name=item.display_name),
                last_met_on=item.last_met_on,
                overall=record_out(item.record.overall),
                singles=record_out(item.record.singles),
                doubles=record_out(item.record.doubles),
            )
            for item in found.opponents
        ],
    )


class HighlightsQuery(Schema):
    """The match format to look at."""

    format: MatchFormat = Field(
        description="singles or doubles. Doubles covers every doubles match, "
        "whatever its kind."
    )


class HighlightMatchOut(Schema):
    """One of your matches, with the other team's rating at the time.

    The chance is the rating engine's, and the rating is as it is shown. Both
    are from the newest recalculation, so they can change for a past match.
    """

    code: str = Field(description="The match's OPEN Code.")
    played_on: date = Field(description="The date played, as recorded.")
    result: MatchResult = Field(
        description="win when your team won more games, loss when it won fewer, "
        "neither when both won as many, or the match has no game."
    )
    win_chance: float | None = Field(
        ge=0,
        le=1,
        description="Your team's chance to win just before the match, as a "
        "fraction from 0 to 1. Null when the engine gave none.",
    )
    opponents: list[ParticipantOut] = Field(
        description="Who you played against: one player in singles, two in doubles."
    )
    opponent_rating: float = Field(
        description="The other team's rating just before the match: "
        f"in doubles, the plain mean of the two players' ratings, each as it "
        f"is shown. {SHOWN_RATING}"
    )
    opponent_reliability: float = Field(
        description="The reliability of that rating as of just after the match, "
        "from 0 to 100: in doubles, the plain mean of the two players'. The one "
        "before the match is not stored. Always show it with the rating."
    )
    provisional: bool = Field(
        description="True when the values come from the update made when the "
        "match was confirmed, not yet from a replay of the ledger. They can "
        "change at the next replay."
    )


class UpsetsOut(Schema):
    """Matches won by the team with the lower chance, for you and against you."""

    state: ShownState = Field(
        description="Counts upsets for and against you: empty (none) or ready."
    )
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    won_count: int = Field(
        ge=0,
        description="Matches your team won with a chance under "
        f"{UPSET_CHANCE:.0%}. Exactly {UPSET_CHANCE:.0%} is not an upset.",
    )
    lost_count: int = Field(
        ge=0,
        description="Matches your team lost to one with a chance under "
        f"{UPSET_CHANCE:.0%}.",
    )
    matches_left_out: int = Field(
        ge=0,
        description="Matches that count toward ratings and were not looked at "
        "for upsets: those in the outer matches_left_out, and those the engine "
        "gave no chance for.",
    )
    won: list[HighlightMatchOut] = Field(
        description=f"The newest {UPSETS_LIMIT} matches of won_count, newest first."
    )
    lost: list[HighlightMatchOut] = Field(
        description=f"The newest {UPSETS_LIMIT} matches of lost_count, newest first."
    )


class BestWinsOut(Schema):
    """Your wins against the highest rated teams."""

    state: ShownState = Field(
        description="Counts wins: empty (none), sparse under the minimum (matches "
        "is empty), or ready."
    )
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    wins_count: int = Field(ge=0, description="Every match compared that you won.")
    matches: list[HighlightMatchOut] = Field(
        description=f"At most {BEST_WINS_LIMIT} wins, highest opponent_rating "
        "first, then newest first. Empty until the part is ready."
    )


class RatingGapOut(Schema):
    """Your results against teams rated about this much above or below yours.

    The gap is the other team's rating minus your team's, both just before
    the match. In doubles a team's rating is the plain mean of its players'.
    It is the gap OPEN calculates with. From parameter set v2 on, it can
    differ from the gap between the ratings shown when a rating is below 2.5.
    """

    name: Literal["much_lower", "lower", "even", "higher", "much_higher"] = Field(
        description="How the other team was rated next to yours."
    )
    gap_from: float | None = Field(
        description="The low end of the gap. Included in higher and much_higher, "
        "and not in lower and even. Null for much_lower, which has none."
    )
    gap_to: float | None = Field(
        description="The high end of the gap. Included in much_lower and lower, "
        "and not in even and higher. Null for much_higher, which has none."
    )
    state: ShownState = Field(description=f"Counts matches in the group: {_STATE}")
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    matches_count: int = Field(
        ge=0,
        description="Your matches in the group, those that neither team won included.",
    )
    won: int = Field(ge=0, description="Those your team won.")
    lost: int = Field(ge=0, description="Those your team lost.")
    share: float | None = Field(
        ge=0,
        le=1,
        description="won out of won and lost, as a fraction from 0 to 1. Null "
        f"under {RATING_GAP_MINIMUM} matches, and when none was won or lost.",
    )
    provisional: bool = Field(
        description="True when a match in the group has provisional values, so the "
        "group can change at the next replay."
    )


class HighlightsOut(Schema):
    """Your upsets, best wins, and results by rating gap, in one format.

    Every chance and rating can change: no OPEN rating is live yet.
    """

    format: MatchFormat = Field(description="The match format asked for.")
    matches_compared: int = Field(
        ge=0, description="Your matches that the parts below are about."
    )
    matches_left_out: int = Field(
        ge=0,
        description="Matches that count toward ratings and are in no part below: "
        "their values are not worked out yet, the engine did not count the "
        "match, or a player in it has an inactive account. It does not say which.",
    )
    upsets: UpsetsOut = Field(description="Upsets, for you and against you.")
    best_wins: BestWinsOut = Field(
        description="Your wins against the highest rated teams."
    )
    rating_gaps: list[RatingGapOut] = Field(
        description="Your results by rating gap: always the same five groups, from "
        "much_lower to much_higher."
    )
    demonstration: Literal[True] = Field(
        description="Always true: no OPEN rating is live yet, so every chance and "
        "rating can change."
    )


def _highlight_match_out(match: RatedMatch) -> HighlightMatchOut:
    stored = match.stored
    return HighlightMatchOut(
        code=stored.code,
        played_on=stored.played_on,
        result=MatchResult(stored.result.value),
        win_chance=stored.win_chance,
        opponents=[
            ParticipantOut(code=player.code, display_name=player.display_name)
            for player in match.opponents
        ],
        opponent_rating=match.opposing_team.shown_rating,
        opponent_reliability=match.opposing_team.reliability,
        provisional=stored.provisional,
    )


def highlights_out(found: Highlights) -> HighlightsOut:
    upsets, best_wins = found.upsets, found.best_wins
    return HighlightsOut(
        format=found.format,
        matches_compared=found.matches_compared,
        matches_left_out=found.matches_left_out,
        upsets=UpsetsOut(
            state=upsets.state,
            minimum=upsets.minimum,
            needed=upsets.needed,
            won_count=upsets.won_count,
            lost_count=upsets.lost_count,
            matches_left_out=upsets.matches_left_out,
            won=[_highlight_match_out(match) for match in upsets.won],
            lost=[_highlight_match_out(match) for match in upsets.lost],
        ),
        best_wins=BestWinsOut(
            state=best_wins.state,
            minimum=best_wins.minimum,
            needed=best_wins.needed,
            wins_count=best_wins.wins_count,
            matches=[_highlight_match_out(match) for match in best_wins.matches],
        ),
        rating_gaps=[RatingGapOut.from_orm(group) for group in found.rating_gaps],
        demonstration=DEMONSTRATION_RATINGS,
    )


class MatchMapQuery(Schema):
    """The match format to map."""

    format: MatchFormat = Field(
        description="singles or doubles. Doubles covers every doubles match, "
        "whatever its kind."
    )


class MatchMapItemOut(Schema):
    """One of your matches, with the other team's rating at the time.

    The rating is as it is shown, from the newest recalculation, so it can
    change for a past match.
    """

    code: str = Field(description="The match's OPEN Code.")
    played_on: date = Field(description="The date played, as recorded.")
    result: MatchResult = Field(
        description="win when your team won more games, loss when it won fewer, "
        "neither when both won as many, or the match has no game."
    )
    opponent_rating: float = Field(
        description="The other team's rating just before the match: "
        f"in doubles, the plain mean of the two players' ratings, each as it "
        f"is shown. {SHOWN_RATING}"
    )
    opponent_reliability: float = Field(
        description="The reliability of opponent_rating as of just after the "
        "match, from 0 to 100: in doubles, the plain mean of the two players'. "
        "The one before the match is not stored. Always show it with the rating."
    )
    provisional: bool = Field(
        description="True when the values come from the update made when the "
        "match was confirmed, not yet from a replay of the ledger. They can "
        "change at the next replay."
    )


class MatchMapOut(Schema):
    """Your matches by the other team's rating at the time, in one format.

    Every rating can change: no OPEN rating is live yet.
    """

    format: MatchFormat = Field(description="The match format asked for.")
    state: ShownState = Field(
        description="Goes by matches_compared: empty (none), sparse under the "
        "minimum (matches is empty), or ready."
    )
    minimum: int = Field(description=_MINIMUM)
    needed: int = Field(ge=0, description=_NEEDED)
    matches_compared: int = Field(
        ge=0,
        description="Your matches that count toward ratings and have ratings to "
        "show, listed or not.",
    )
    matches_left_out: int = Field(
        ge=0,
        description="Matches that count toward ratings and are never listed: "
        "their values are not worked out yet, the engine did not count the "
        "match, or a player in it has an inactive account. It does not say which.",
    )
    older_matches_count: int = Field(
        ge=0,
        description="Matches of matches_compared that are older than the ones "
        f"listed: 0 up to {MATCH_MAP_LIMIT} matches, and 0 until the state is "
        "ready.",
    )
    matches: list[MatchMapItemOut] = Field(
        description=f"The newest {MATCH_MAP_LIMIT} matches of matches_compared, "
        f"in the order played, oldest first. Empty under {MATCH_MAP_MINIMUM}."
    )
    demonstration: Literal[True] = Field(
        description="Always true: no OPEN rating is live yet, so every rating can "
        "change."
    )


def _match_map_item_out(match: RatedMatch) -> MatchMapItemOut:
    stored = match.stored
    return MatchMapItemOut(
        code=stored.code,
        played_on=stored.played_on,
        result=MatchResult(stored.result.value),
        opponent_rating=match.opposing_team.shown_rating,
        opponent_reliability=match.opposing_team.reliability,
        provisional=stored.provisional,
    )


def match_map_out(found: MatchMap) -> MatchMapOut:
    return MatchMapOut(
        format=found.format,
        state=found.state,
        minimum=found.minimum,
        needed=found.needed,
        matches_compared=found.matches_compared,
        matches_left_out=found.matches_left_out,
        older_matches_count=found.older_matches_count,
        matches=[_match_map_item_out(match) for match in found.matches],
        demonstration=DEMONSTRATION_RATINGS,
    )


class GroupStandingQuery(Schema):
    """The official rating to compare."""

    rating_format: OfficialRatingFormat = Field(
        description="The official rating: singles or doubles. Mixed, men's, and "
        "women's doubles are category stats and have no group standing."
    )


class GroupStandingOut(Schema):
    """Where you stand in one group, or why there is no standing.

    Exactly one of standing and reason is set.
    """

    standing: Standing | None = Field(
        description="Among the players counted in your group: top_25 (at least "
        "75 percent of their ratings are lower than yours), top_50 (at least "
        "half are), or middle_or_below (around or below the middle). It never "
        "claims too much, but close to a line it can say less than is true. "
        "Null when there is a reason."
    )
    group: str | None = Field(
        description="Your group, by its name in the chart: an age band such as 50 "
        "and over, or a division (mens or womens). Age bands merge, so show the "
        "name as it is, never a fixed list. Null without a standing."
    )
    released_on: date | None = Field(
        description="The date of the monthly chart your rating is compared "
        "with. Null without a standing."
    )
    reason: NoStanding | None = Field(
        description="Why there is no standing, the first that fits. under_18: "
        "you are under 18, or, for the age group, were not yet 18 on January 1 "
        "of the chart's year. not_in_rankings: ranking_visibility is private. "
        "detail_hidden: age_group_visibility, or gender_division_visibility, is "
        "private. not_established: you have no rating in this format, or it is "
        "not established yet. provisional: your rating is new or changed "
        "since the last full recalculation, so wait for the next one. not_enough_players: the "
        f"group has fewer than {GROUP_STANDING_MINIMUM} players counted, or the "
        "chart has too few to show. unavailable: there is nothing to compare "
        "with right now. Null when there is a standing."
    )


class GroupStandingsOut(Schema):
    """Where you stand in your age group and in your division, in one format.

    Both can change: no OPEN rating is live yet.
    """

    rating_format: OfficialRatingFormat = Field(
        description="The official rating asked for."
    )
    age: GroupStandingOut = Field(
        description="In your age group, by your age on January 1 of the chart's year."
    )
    division: GroupStandingOut = Field(description="In your gender division.")
    demonstration: Literal[True] = Field(
        description="Always true: no OPEN rating is live yet, so every standing can "
        "change."
    )


def group_standings_out(found: GroupStandings) -> GroupStandingsOut:
    return GroupStandingsOut(
        rating_format=found.rating_format,
        age=GroupStandingOut.from_orm(found.age),
        division=GroupStandingOut.from_orm(found.division),
        demonstration=DEMONSTRATION_RATINGS,
    )


class PredictionGroupOut(Schema):
    """The matches the engine gave a similar chance, and how they turned out.

    Every chance and rate is a fraction from 0 to 1, as published.
    """

    chance_from: float = Field(
        ge=0, le=1, description="The lower edge of the group's predicted chances."
    )
    chance_to: float = Field(
        ge=0, le=1, description="The upper edge of the group's predicted chances."
    )
    predicted_chance: float = Field(
        ge=0,
        le=1,
        description="The mean chance of winning the engine gave, for one team in "
        "each match.",
    )
    win_rate: float = Field(
        ge=0,
        le=1,
        description="How often that team won: the share of the group's matches, "
        "each counted once, from 0 to 1.",
    )
    win_rate_low: float = Field(
        ge=0, le=1, description="The low end of the win rate's 95% range."
    )
    win_rate_high: float = Field(
        ge=0, le=1, description="The high end of the win rate's 95% range."
    )
    matches_count: int = Field(ge=1, description="How many matches are in the group.")
    small: bool = Field(
        description=f"True when the group has fewer than {SMALL_GROUP_MATCHES} "
        "matches, so its win rate says little. Show this with the group."
    )


class RoundedCountOut(Schema):
    """A rounded number of players or matches. Exactly one of the two is set."""

    at_least: int | None = Field(
        description="The count rounded down to the nearest 10: show 30 as "
        '"30 or more". Null when fewer_than is set.'
    )
    fewer_than: int | None = Field(
        description='The count is under this, zero included: show 10 as "fewer '
        'than 10". Null when at_least is set.'
    )


class CommunityGroupOut(Schema):
    """One group of a chart: a rounded count, or a size range and how its
    players are rated."""

    name: str = Field(
        description="A rating band such as 3.0 to 3.5, an age band such as 18 to "
        "29, or 70 and over, a division (mens or womens), a month as YYYY-MM, a "
        "weekday in English from monday to sunday, or singles or doubles. Age "
        "bands merge like rating bands, so show the name as it is, never a "
        "fixed list."
    )
    rating_from: float | None = Field(
        description="The lower end of a rating band, which the band holds. Null "
        "in every chart but rating_spread."
    )
    rating_to: float | None = Field(
        description="The upper end of a rating band. A rating of exactly this is "
        "in the next band, except that the last band also holds 8.0. Null in "
        "every chart but rating_spread."
    )
    count: RoundedCountOut | None = Field(
        description="How many players or matches the group has, rounded. Null in "
        "ratings_by_age and ratings_by_division, which give a size."
    )
    size: SizeRange | None = Field(
        description="About how many players the group has, as a range. Set only "
        "in ratings_by_age and ratings_by_division."
    )
    median: float | None = Field(
        description="The middle rating of the group, rounded to 0.1: about half "
        "of its players are rated at or under it. Set only in ratings_by_age "
        "and ratings_by_division."
    )
    middle_low: float | None = Field(
        description="The low end of the middle half: about a quarter of the "
        "group's players are rated at or under it. Rounded to 0.1. Set only in "
        "ratings_by_age and ratings_by_division."
    )
    middle_high: float | None = Field(
        description="The high end of the middle half: about three quarters of "
        "the group's players are rated at or under it. Rounded to 0.1. Set only "
        "in ratings_by_age and ratings_by_division."
    )


class CommunityProgressOut(Schema):
    """How close a sparse chart is to its minimum."""

    so_far: RoundedCountOut
    minimum: int = Field(
        description="How many the chart needs to show: players for "
        "rating_spread, matches for the others."
    )


class LivePredictionGroupOut(Schema):
    """The matches in OPEN with a similar chance, and how they turned out.

    Every chance and rate is a fraction from 0 to 1.
    """

    chance_from: float = Field(
        ge=0, le=1, description="The lower edge of the group's predicted chances."
    )
    chance_to: float = Field(
        ge=0, le=1, description="The upper edge of the group's predicted chances."
    )
    predicted_chance: float | None = Field(
        ge=0,
        le=1,
        description="The mean chance of winning the engine gave the counted "
        "team, rounded to 0.01. Null in a group with fewer than 20 matches.",
    )
    win_rate: float | None = Field(
        ge=0,
        le=1,
        description="How often that team won, rounded to 0.01. In upset_rate it "
        "is the share of upsets. Null in a group with fewer than 20 matches.",
    )
    matches: RoundedCountOut = Field(
        description='The rounded number of matches. "Fewer than 20" can be none: '
        "never show it as zero."
    )


class LivePredictionsOut(Schema):
    """One chart of how predictions turned out in OPEN, as of its last release."""

    status: Literal["published", "sparse"] = Field(
        description="published: show the groups. sparse: OPEN has too few "
        "predicted matches yet, so show the progress."
    )
    released_on: date = Field(
        description="The UTC date the chart was made. It is made again at most "
        "once a week, and only after enough new matches, so it can be weeks old: "
        "show the date."
    )
    methods_version: str = Field(
        description="The version of the rounding and hiding rules that made it."
    )
    demonstration: bool = Field(
        description="True when the chances come from ratings that are not final, as "
        "while no OPEN rating is live: say so where you show them."
    )
    engine_version: str | None = Field(
        description="The version of the rating engine that worked out every "
        "chance. Null in a sparse chart."
    )
    parameters_version: str | None = Field(
        description="The fingerprint of the engine settings behind every chance. "
        "Null in a sparse chart."
    )
    progress: CommunityProgressOut | None = Field(
        description="How close a sparse chart is to its minimum. Null in a "
        "published one."
    )
    matches: RoundedCountOut | None = Field(
        description="How many matches the chart covers, at the least: show 200 "
        'as "200 or more". Null in a sparse chart, which has progress.'
    )
    method: list[str] = Field(
        description="What the chart counts and how, in short plain sentences. "
        "Show them with the chart."
    )
    groups: list[LivePredictionGroupOut] = Field(
        description="Every group, lowest chance first. Empty in a sparse chart. "
        "Do not add their matches up: they are rounded down."
    )


class PredictionResultsOut(Schema):
    """How the engine's predictions turned out, in the published evaluation and
    in OPEN's own matches.

    Every field but live_predictions and upset_rate is about the evaluation.
    """

    demonstration: Literal[True] = Field(
        description="Always true: the rating engine is a demonstration package."
    )
    matches_count: int = Field(description="How many matches the results cover.")
    clubs_count: int = Field(description="How many clubs the matches come from.")
    format: MatchFormat = Field(description="The only match format the results cover.")
    production_configuration: bool = Field(
        description="Whether the results are for the engine settings OPEN uses now."
    )
    limits: list[str] = Field(
        description="What the results do not show, in short plain sentences. "
        "Show them with the results."
    )
    report_url: str = Field(description="The published report the table is from.")
    method_url: str = Field(description="How the evaluation was done.")
    small_group_matches: int = Field(
        description="A group with fewer matches than this is marked small."
    )
    groups: list[PredictionGroupOut] = Field(
        description="The published table, lowest predicted chance first."
    )
    live_predictions: LivePredictionsOut | None = Field(
        description="How often predictions came true in OPEN's own matches. Null "
        "when there is no release of it now: say that it is not available."
    )
    upset_rate: LivePredictionsOut | None = Field(
        description="How often the team with the lower chance won, in OPEN's own "
        "matches, in groups up to 0.5. Null as for live_predictions."
    )


ServedChart = Literal[
    "rating_spread",
    "ratings_by_age",
    "ratings_by_division",
    "matches_by_month",
    "matches_by_weekday",
    "matches_by_format",
]
# The charts the operation gives, in the order it gives them.
SERVED_CHARTS: Final[tuple[ServedChart, ...]] = get_args(ServedChart)
# The charts that ``get_prediction_results`` gives instead, by their field.
SERVED_PREDICTION_CHARTS: Final = ("live_predictions", "upset_rate")


class CommunityChartOut(Schema):
    """One community chart, as of its last release."""

    chart: ServedChart
    rating_format: OfficialRatingFormat | None = Field(
        description="Which rating a chart of ratings is about, singles or "
        "doubles: show the one the viewer picks. Null for a chart of matches, "
        "which covers both together."
    )
    status: Literal["published", "sparse"] = Field(
        description="published: show the groups. sparse: OPEN has too few "
        "players or matches for this chart yet, so show the progress if there "
        "is any."
    )
    released_on: date = Field(
        description="The UTC date the chart was made. The numbers do not change "
        "until the next release."
    )
    methods_version: str = Field(
        description="The version of the rounding and hiding rules that made it."
    )
    demonstration: bool = Field(
        description="Whether the chart shows ratings or predictions that are not "
        "final: no OPEN rating is live yet. False for a chart of plain match counts."
    )
    progress: CommunityProgressOut | None = Field(
        description="Set only on a sparse rating_spread or chart of matches. "
        "Null there once the minimum is met: a rating_spread stays sparse while "
        "its players are in fewer than three bands. Always null for "
        "ratings_by_age and ratings_by_division."
    )
    note: str | None = Field(
        description="A sentence to show with the chart. Set on a published "
        "ratings_by_division, whether or not anyone hides their division, and "
        "null otherwise."
    )
    groups: list[CommunityGroupOut] = Field(
        description="Every group of the chart, in the order to show them. Empty "
        "when the chart is sparse."
    )


class CommunityInsightsOut(Schema):
    """The community charts, the same for everyone."""

    charts: list[CommunityChartOut] = Field(
        description="The released charts. One that has no release now is left out."
    )


class StoredPredictionsOut(Schema):
    """OPEN's own part of ``PredictionResultsOut``, as it is cached."""

    live_predictions: LivePredictionsOut | None
    upset_rate: LivePredictionsOut | None
