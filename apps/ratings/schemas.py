"""Response schemas for Ratings and rating history (issue #53).

A rating is always returned with its reliability: the OPEN standard
requires any app that shows an OPEN rating to show its reliability next
to it, and with ``established``. The descriptions tell apps to show players
the reliability or its level and the label "Pilot rating", never the word
"provisional" (ADR 0167). Confirmed self-reported matches count, at a lower
weight than matches from an organized event, and never make a rating
established on their own (openpickleball/.github#14 as amended, issue
#418). A player with only self-reported matches stays below 60
reliability (the engine's rule, ADR 0161), and the description of every
``reliability`` and ``reliability_level`` field says so. Each rating and
history item also carries ``reliability_level`` (issue #488, ADR 0110),
a label for that row's stored reliability and ``established``, so every
app shows the same level. Every rating is a demonstration rating while
the engine is a demonstration package, so every entry, and the lookup's
answer, carries ``demonstration: true``.
A rating and a change are sent through ``apps.ratings.shown`` (issue #863,
ADR 0170): a rating of parameter set ``v1`` as stored, a later one never
below 2.0. Every other value is returned as stored, and none is rounded
(hard rule 2). No row id or replay id is returned.

``ReliabilityPathOut`` says what would raise a current rating's
reliability (issue #567, ADR 0163): the engine's own estimate, stored with
the rating and served as stored, with the engine version of that row. A
current rating carries it; ranking entries, history items, recap ratings,
and stats means do not. Its assumed match can hold the date of the
player's last match, which a ranking never shows (ADR 0074).

Singles and doubles are the only official OPEN ratings (ADR 0103). The
mixed, men's, and women's doubles values are category stats: the engine
computes them and the player's app still gets them, but every rating and
history item carries ``official``, true only for singles and doubles, and
only the official ratings have rankings.

The rating lookup answers with ``PlayerRatingLookupOut``, whose items
(``LookupRatingOut``) add a ``percentile`` (issue #57, ADR 0109): a stat,
not a rating, null outside singles and doubles and whenever the player is
not in the population. Partner reads keep ``PlayerRatingsOut`` and
``RatingOut``, which never carry it.

``PlayerPeakRatingsOut`` is a player's peak ratings (issue #174, ADR 0079):
per rating format the highest rating from a match in the window, and over all
matches, picked by the stored rating and sent as the shown one, each with its own reliability, and once the replay behind
them all. Only a match that left the player with ``minimum_reliability`` or
more counts, and the answer states that number (issue #866). It carries no
``established`` and no ``reliability_level``: the engine reports neither for
one match.

A rating history item names the Match behind a live update by its OPEN
Code, only when the viewer may see that Match (issue #359): the caller
passes the code it may show, or None (``apps.ratings.api``: never for a
replay or removed row; for another Account only for a live update from a
singles Match confirmed now, while the opponent's Account is active, so
their current ratings and rating history are shown to it, ADR 0097).

``MatchRatingChangeOut`` is the change one match made to a player's rating
(issue #465, ADR 0101): the change to send in singles or overall doubles and
its ``provisional`` field, labeled ``demonstration: true``. The player gets it
from the match's current ``MatchUpdate`` row, and anyone else from the live
update in the player's rating history (issue #702, ADR 0166).
The player is the viewer on their own matches, and the listed player on a
player's match list (issue #787, ADR 0156).

``PlayerStatsOut`` is a player's stats per rating format (issue #359):
plain counts, sums, and means of stored game scores and shown ratings,
each rating mean with the mean reliability of the same players, labeled
``demonstration: true`` like the ratings they sit next to.

``PlayerPartnerStatsOut`` and ``HeadToHeadOut`` are a player's partner
records and head-to-head record (issue #56): plain counts of counted
matches, with no rating and no rating format. A player whose Account is
inactive shows as ``ParticipantOut`` with no code, as in a match (ADR
0015, ADR 0139). Only the player's own partner list has
``PartnershipVersusExpectedOut`` (issue #732): how their team did with each
partner against what the engine expected, never about the partner.

``PlayerPerformanceOut`` is the signed-in player's results against what
their rating predicted (issue #55, ADR 0162): shares of points from the
stored ``MatchUpdate`` rows, their differences, and the plain mean. It
names no other player, no rating, and no doubles category.

``RankingQuery`` and ``RankingOut`` are a player ranking (issue #259,
ADR 0074): OPEN Codes, display names, and ratings with their reliability
only, no row id, no match, and no count. Only singles and doubles have
rankings (``OfficialRatingFormat``, ADR 0103). ``ClubRankingQuery`` and
``ClubRankingOut`` are the same for one Club's members (#886, ADR 0175),
with no area and nothing that says a member was left out.

``PartnerRatingsOut`` is a partner's batch rating lookup (#83): one
``PartnerRatingResultOut`` per value the partner sent, in request order,
each echoing that value and, when the player is found and shared with
partners, their OPEN Code, profile link, and singles and doubles ratings
as ``RatingOut`` (a doubles category names the gender division).
With ``include_peaks`` a found player also has ``PartnerPeakRatingsOut``
(issue #174): singles and doubles peaks, with no date of a match.
A player not shared with partners is answered exactly like an unknown
one. No name, birth date, gender, or payment field (hard rule 7).

``YearRatingOut`` is the signed-in player's shown rating before and after
a calendar year in one official rating (issue #737), each a
``StoredRatingOut``, with no difference between them (ADR 0101).
``MonthRatingOut`` is the same for a calendar month (issue #782).

``RatingSimulationOut`` is what a finished score would do to the signed-in
player's own rating (issue #736, ADR 0160): their change alone, never
another player's change, rating, or last match date.

``RatingStatusOut`` is the public rating status (#140, ADR 0069): times,
an age, and versions only, never a rating or a code. ``engine_version``
is the installed engine's version (#482, ADR 0096).
"""

import re
from dataclasses import asdict
from datetime import date, datetime
from typing import Annotated, Final, Literal

from django.conf import settings
from ninja import Field, Schema
from ninja.schema import DjangoGetter
from pydantic import (
    BeforeValidator,
    ConfigDict,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from apps.matches.models import (
    OFFICIAL_RATING_FORMATS,
    BestOf,
    GameTarget,
    MatchFormat,
    MatchType,
    OfficialRatingFormat,
    RatingFormat,
    WinBy,
)
from apps.matches.played_range import ACTIVITY_MAX_DAYS, ActivityRange
from apps.matches.schemas import MAX_GAME_ENTRIES, ParticipantOut, _at_most
from apps.matches.submission_format import PlatformPlayerId
from apps.players.models import has_refused_character
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType
from apps.ratings.match_changes import MatchRatingChange
from apps.ratings.models import RatingChangeKind, RatingHistory, RatingState
from apps.ratings.peaks import Peak, PeakRatings, PeakReplay
from apps.ratings.performance import PERFORMANCE_MINIMUM, Performance
from apps.ratings.rankings import Area, RankingPage
from apps.ratings.records import HeadToHead, PartnerRecord, RecordCounts
from apps.ratings.reliability import ReliabilityLevel, reliability_level
from apps.ratings.shown import shown_history_change, shown_rating
from apps.ratings.stats import SHARED_KEYS, FormatStats
from apps.ratings.year_ratings import YearRating

# True while the engine is a demonstration package (CLAUDE.md, decision Q4).
DEMONSTRATION_RATINGS: Final = True

# What a rating and a change are in every answer (issue #863, ADR 0170).
SHOWN_RATING: Final = (
    "It is never below 2.0. From parameter set v2 on, a rating below 2.5 is "
    "compressed to stay at 2.0 or above, so it can differ from the number OPEN "
    "calculates with."
)
SHOWN_CHANGE: Final = (
    "From parameter set v2 on, it is the difference between the ratings before "
    "and after as they are shown, at two decimals. Under v1 it is the rating "
    "engine's own change, with more decimals."
)
_RATING: Final = f"The rating. {SHOWN_RATING}"
_RATING_AFTER: Final = f"The rating after the change. {SHOWN_RATING}"
SHOWN_CHANGE_NULL: Final = (
    "Null for a replay or removed row, and when the rating before it is from "
    "another parameter set."
)
_DELTA: Final = (
    f"The change the live update made to the rating. {SHOWN_CHANGE} {SHOWN_CHANGE_NULL}"
)

# How much each kind of match counts, and what to show players, for every
# rating's description (openpickleball/.github#14 as amended, issue #418,
# ADR 0167).
_MATCHES_COUNT = (
    "Confirmed self-reported matches count toward the rating and its "
    "reliability, but less than matches from an organized event: a "
    "tournament, a league, or verified rec play."
)
_WHAT_TO_SHOW = (
    "Show players the rating with its reliability or reliability_level and, "
    'while no OPEN rating is live, the label "Pilot rating". While '
    "established is false, the level is new or building, which already says "
    'so: add no other label, and do not show players the word "provisional".'
)
# The engine's rule since 1.1.0 (ADR 0161). A test checks the 60 and the 3
# against the loaded config.
_SELF_REPORTED_RULE = (
    "A player with only self-reported matches stays below 60, however many "
    "they play: 60 or more needs at least 3 matches from a tournament, a "
    "league, or verified rec play in the same rating format."
)
# History, recaps, the data export, and ratings no replay has reached yet
# can still hold a value from before the rule. A peak cannot: every replay
# replaces the rows it is read from.
_SELF_REPORTED_CAP = (
    _SELF_REPORTED_RULE + " A value stored before this rule started can show more."
)
_RELIABILITY = (
    "OPEN-earned reliability, 0 to 100. The OPEN standard requires any app "
    "that shows an OPEN rating to show its reliability next to it. "
    + _MATCHES_COUNT
    + " "
    + _SELF_REPORTED_CAP
    + " "
    + _WHAT_TO_SHOW
)
# A plain label for the stored reliability (issue #488, ADR 0110).
_RELIABILITY_LEVEL = (
    "A plain label for this rating's OPEN-earned reliability. new: below "
    "30. building: 30 or more, but not reliable. reliable: 60 or more, "
    "and only once the rating is established, so the level never says "
    "reliable while established is false. It compares the stored "
    "reliability as is, never rounded, so 59.6 is building. The OPEN "
    "standard requires any app that shows an OPEN rating to show its "
    "reliability next to it. Apps should show this level rather than "
    "their own thresholds. " + _SELF_REPORTED_CAP
)
_PROVISIONAL = (
    "True when the rating holds live updates not yet confirmed by a replay of "
    "the ledger, or was never replayed. A provisional rating can change at "
    "the next replay. This is apart from established, and it is a field for "
    'your code: do not show players the word "provisional". While no OPEN '
    'rating is live, the label "Pilot rating" already says that the rating '
    "can change."
)
_ESTABLISHED = (
    "True once the engine labels the rating established: its reliability "
    "has reached the engine's threshold and the player has enough matches "
    "from a tournament, a league, or verified rec play in this rating "
    "format. Confirmed self-reported matches count toward "
    "the rating, at a lower weight, but never make it established on their "
    "own. " + _WHAT_TO_SHOW
)
_PILOT_SPEC = (
    " Until the governing board approves an official spec, it names a pilot "
    "spec, such as `pilot-1`, which is not an official OPEN rating spec. Each "
    "one is published at "
    "https://github.com/openpickleball/rating-spec/tree/main/pilot."
)
_SPEC_VERSION = "The rating spec the rating follows." + _PILOT_SPEC
_DEMONSTRATION = (
    "Always true: no OPEN rating is live yet. Where you show these numbers, "
    "say that they are not final and can change."
)
# In the partner contract the field is a plain boolean, so OPEN ratings can
# go live without breaking it (#916, ADR 0121).
_PARTNER_DEMONSTRATION = (
    "True while no OPEN rating is live, so always true today. It becomes "
    "false once OPEN ratings are live. While it is true, say where you show "
    "these numbers that they are not final and can change."
)
# Singles and doubles are the only official OPEN ratings; mixed, men's,
# and women's doubles are category stats (ADR 0103).
_OFFICIAL = (
    "True for the two official OPEN ratings, singles and doubles. False for "
    "mixed, men's, and women's doubles: those are category stats, not "
    "official OPEN ratings, and have no ranking. Show them as stats, apart "
    "from the official ratings."
)
# A partner gets only singles and doubles (``SHARED_KEYS``, ADR 0086), so
# every item it gets is official.
_PARTNER_OFFICIAL = (
    "Always true: a partner gets only the two official OPEN ratings, singles "
    "and doubles, never a mixed, men's, or women's doubles category stat."
)
_PLAY_DETAIL_SHOWN = (
    "The player sees it on their own ratings, except in a preview with "
    "view_as, which answers as anyone else. Anyone else sees it only on the "
    "singles and doubles ratings, and gets null on the mixed, men's, and "
    "women's doubles category stats, whose counts and dates could be tied to "
    "matches and name the other players' gender divisions."
)
_MATCHES_PLAYED = (
    "How many matches the rating rests on: the confirmed matches the engine "
    "counted in this rating format, as of the rating's last change. "
    + _PLAY_DETAIL_SHOWN
)
_LAST_PLAYED = (
    "The date of the player's latest match the engine counted in this rating "
    "format; null when there is none. " + _PLAY_DETAIL_SHOWN
)
# What would raise the reliability (#567, ADR 0163).
_RELIABILITY_PATH = (
    "What would raise this rating's reliability to the level the engine "
    "needs for an established rating, as the engine estimated it together "
    "with this rating. Null for a rating stored before OPEN kept this, until "
    "the rating is next updated. " + _PLAY_DETAIL_SHOWN
)
_ESTIMATE = (
    "An estimate, not a promise: it assumes that every match is like "
    "assumed_match, that each one counts, and that nothing else changes. "
    "Real matches can weigh more or less, so the real number can differ."
)
_NULL_COUNT = (
    "Null when it would take more than 1,000 such matches, or when the target "
    "cannot be reached this way. 0 when the rating is already there."
)


class AssumedMatchOut(Schema):
    """The match every count in a reliability path assumes.

    The engine picks it. Real matches differ, so show the counts as
    estimates and say what they assume.
    """

    match_type: MatchType = Field(description="The kind of match assumed.")
    best_of: int = Field(description="The most games the assumed match can have.")
    games_played: int = Field(description="How many games it is taken to have had.")
    game_target: int = Field(description="The points each game is played to.")
    effective_weight: float = Field(
        description="How much the engine counts the assumed match for. A real "
        "match can weigh more or less."
    )
    played_on: date = Field(
        description="The date the estimate was made for: every assumed match is "
        "taken to be played on it. It is the date the reliability was measured "
        "at."
    )


class ReliabilityPathOut(Schema):
    """What would raise a rating's reliability, as the engine estimates it.

    The counts are estimates, not promises: they assume that every match is
    like assumed_match, and real matches differ. A null count means that it
    would take more than 1,000 such matches, or that the target cannot be
    reached that way. All three
    counts are 0 for an established rating. The target is the engine's
    threshold for an established rating.
    """

    target: float = Field(
        description="The reliability to reach, 0 to 100: the engine's threshold "
        "for an established rating."
    )
    verified_matches_needed: int = Field(
        description="How many more matches from a tournament, a league, or "
        "verified rec play the player needs in this rating format before the "
        "rating can be established. Self-reported matches never count here. 0 "
        "when the player has enough."
    )
    matches_needed_new_contacts: int | None = Field(
        description="How many more matches would reach the target if every other "
        "player in each match is someone new. " + _ESTIMATE + " " + _NULL_COUNT
    )
    matches_needed_same_contacts: int | None = Field(
        description="How many more matches would reach the target if the player "
        "keeps playing with and against the same people. "
        + _ESTIMATE
        + " "
        + _NULL_COUNT
    )
    connectivity_capped: bool = Field(
        description="True when the player's reliability is held below the target "
        "because the people they play are not connected to the main network of "
        "players. More matches alone do not reach the target then, so both "
        "match counts are null."
    )
    assumed_match: AssumedMatchOut = Field(description="The match the counts assume.")
    engine_version: str = Field(
        description="The version of the rating engine that made this estimate, "
        "the same one that produced the rating."
    )


class RatingOut(Schema):
    """A player's current rating in one rating format, with its reliability.

    The OPEN standard requires any app that shows an OPEN rating to show its
    reliability next to it. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change.
    """

    rating: float = Field(description=_RATING)
    reliability: float = Field(description=_RELIABILITY)
    reliability_level: ReliabilityLevel = Field(description=_RELIABILITY_LEVEL)
    reliability_path: ReliabilityPathOut | None = Field(description=_RELIABILITY_PATH)
    provisional: bool = Field(description=_PROVISIONAL)
    established: bool = Field(description=_ESTABLISHED)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: bool = Field(description=_PARTNER_DEMONSTRATION)
    official: bool = Field(description=_OFFICIAL)
    updated_at: datetime = Field(description="When the rating last changed.")
    matches_played: int | None = Field(description=_MATCHES_PLAYED)
    last_played: date | None = Field(description=_LAST_PLAYED)


# The lookup's percentile (#57, ADR 0109): a stat, not a rating.
_PERCENTILE = (
    "The share of the other players in this rating's population whose rating "
    "is lower, from 0 to 100: 100 only when the rating is above every other "
    "player's in the population, 0 when no other rating is lower; equal "
    "ratings get the same value. A stat, not a rating, counted from "
    "ratings that are not final. Only singles and doubles have one. Null on mixed, "
    "men's, and women's doubles, and whenever the player is not in the "
    "population: a rating that is not established or is provisional, a "
    "player not in rankings (a player aged 13 to 17 is not, while the "
    "ranking setting is locked before 18), or a rating format with fewer "
    "than 20 players in it. Refreshed every 15 minutes, so "
    "it can lag the rating; it turns null at once when the player leaves "
    "the population. Every viewer gets the same value."
)


class LookupRatingOut(RatingOut):
    """A player's current rating in the rating lookup, with its percentile.

    The OPEN standard requires any app that shows an OPEN rating to show its
    reliability next to it. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change. The percentile (issue #57) is a
    stat, not a rating.
    """

    percentile: int | None = Field(ge=0, le=100, description=_PERCENTILE)


class PlayerRatingsOut(Schema):
    """A player's current ratings, one per rating format the player has.

    The OPEN standard requires any app that shows an OPEN rating to show its
    reliability next to it. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change.
    """

    code: str = Field(description="The player's OPEN Code.")
    profile_url: str = Field(description="The player's public profile page.")
    demonstration: bool = Field(description=_PARTNER_DEMONSTRATION)
    ratings: dict[RatingFormat, RatingOut] = Field(
        description=(
            "The player's ratings keyed by rating format. Only the formats "
            "the player has a rating in appear; empty when none. singles and "
            "doubles are the two official OPEN ratings. mixed_doubles, "
            "doubles_men, and doubles_women are category stats, not official "
            "OPEN ratings (official is false). Anyone but the player gets "
            "the category stats only while the player's gender division "
            "setting shows them the division."
        )
    )


class PlayerRatingLookupOut(Schema):
    """A player's current ratings in the rating lookup, with percentiles.

    The same as ``PlayerRatingsOut``, which partner reads keep, plus each
    rating's percentile (issue #57, ADR 0109). The OPEN standard requires
    any app that shows an OPEN rating to show its reliability next to it.
    No OPEN rating is live yet, so every rating carries ``demonstration: true``
    and can change.
    """

    code: str = Field(description="The player's OPEN Code.")
    profile_url: str = Field(description="The player's public profile page.")
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    ratings: dict[RatingFormat, LookupRatingOut] = Field(
        description=(
            "The player's ratings keyed by rating format. Only the formats "
            "the player has a rating in appear; empty when none. singles and "
            "doubles are the two official OPEN ratings. mixed_doubles, "
            "doubles_men, and doubles_women are category stats, not official "
            "OPEN ratings (official is false). Anyone but the player gets "
            "the category stats only while the player's gender division "
            "setting shows them the division."
        )
    )


_PEAK_RELIABILITY = (
    "The OPEN-earned reliability the engine stored with this rating, right "
    "after the match that set it, 0 to 100. Never below minimum_reliability. "
    "The OPEN standard requires any app that shows an OPEN rating to show its "
    "reliability next to it. "
    + _MATCHES_COUNT
    + " "
    + _SELF_REPORTED_RULE
    + " A peak does not say whether the rating was established then: the "
    "engine does not report that for one match, so judge it by this value."
)
_REACHED_ON = (
    "The date of the match that set this peak. The player sees every date, "
    "except in a preview with view_as, which answers as anyone else. Anyone "
    "else sees it only on singles, and only when they can see the opponent's "
    "ratings; otherwise it is null and the rating is still shown. Always null "
    "for them on doubles and on mixed, men's, and women's doubles: the date "
    "could name the category of a match."
)
_WINDOW_PEAK = (
    "The player's highest rating from a match played in the window, on or "
    "after window_start, that left them with a reliability of "
    "minimum_reliability or more. Use this one to check which division a "
    "player may enter: it stays up when the rating drops, until the match that "
    "set it leaves the window. It can still go down when matches change: a match "
    "that a player disputes, or that is held as a possible duplicate, does "
    "not count while that is open, and never again if it ends voided, and a "
    "void or a correction changes the ratings after it. Any of these can also "
    "lower the reliability after later matches, so that they stop counting "
    "here. Look at the current rating too: a new match can take up to about a "
    "week to count here, so a rating that just went up can be higher than this "
    "peak until then. OPEN does not decide who may enter an event. Null when "
    "no match in this rating format played in the window counts. That means "
    "not enough reliable matches in the last window_days days, not a low "
    "rating. Matches since the last replay are not in yet. OPEN never fills "
    "it from the current rating or lifetime_high."
)
_LIFETIME_HIGH = (
    "The player's highest rating from any match that left them with a "
    "reliability of minimum_reliability or more, however long ago. A stat to "
    "show on a profile, not for checking divisions. The same as window_peak "
    "when that match is in the window."
)
_WINDOW_DAYS = "How many days the window goes back from today (UTC)."
_WINDOW_START = (
    "The first day of the window. A match counts in it by the date it was "
    "played, this day included."
)
_MINIMUM_RELIABILITY = (
    "The lowest reliability a match must leave the player with, in the rating "
    "format, to count for a peak. A match that leaves less sets no peak, "
    "however high the rating. The same for every player and rating format, "
    "and given also when there is no peak. Show this number rather than "
    "keeping your own copy of it: it can change."
)
_NO_PEAK = (
    "When singles or doubles is missing, there are not enough reliable "
    "matches yet: none left them with minimum_reliability or more. That is "
    "not a low rating. Matches since the last replay are not in yet, which "
    "can take up to about a week, so look at the current rating and its "
    "reliability."
)
_PEAK_REPLAY = (
    "The replay of the match ledger that every peak here comes from. A match "
    "rated since then counts after the next replay, which can take up to "
    "about a week. Null when there is no peak."
)


class ReplayProvenanceOut(Schema):
    """The replay of the match ledger behind an answer: what is needed to
    make its values again.

    It is the newest replay, the same one for every player.
    """

    as_of: date = Field(description="The date the ratings were calculated as of.")
    engine_version: str = Field(description="The version of the rating engine.")
    config_version: str = Field(description="The version of the engine's config.")
    config_fingerprint: str = Field(
        description="A fingerprint of the whole engine config, which changes "
        "when any value in it does."
    )
    params_version: str | None = Field(
        description="The version of the engine's parameter set, or null when it "
        "has none."
    )
    spec_version: str = Field(description="The rating spec used." + _PILOT_SPEC)


class PeakRatingOut(Schema):
    """One peak: the rating right after one match, as it is shown, with its
    reliability.

    The OPEN standard requires any app that shows an OPEN rating to show its
    reliability next to it. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change.
    """

    rating: float = Field(description=_RATING)
    reliability: float = Field(description=_PEAK_RELIABILITY)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    official: bool = Field(description=_OFFICIAL)
    reached_on: date | None = Field(description=_REACHED_ON)


class FormatPeaksOut(Schema):
    """A player's two peaks in one rating format.

    A match counts for both when it left the player with a reliability of
    ``minimum_reliability`` or more, also when its other players are not
    shown. A voided or corrected match never does.
    """

    window_peak: PeakRatingOut | None = Field(description=_WINDOW_PEAK)
    lifetime_high: PeakRatingOut = Field(description=_LIFETIME_HIGH)


class PlayerPeakRatingsOut(Schema):
    """A player's peak ratings, by rating format.

    The OPEN standard requires any app that shows an OPEN rating to show its
    reliability next to it. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change.
    """

    code: str = Field(description="The player's OPEN Code.")
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    window_days: int = Field(description=_WINDOW_DAYS)
    window_start: date = Field(description=_WINDOW_START)
    minimum_reliability: float = Field(description=_MINIMUM_RELIABILITY)
    replay: ReplayProvenanceOut | None = Field(description=_PEAK_REPLAY)
    peaks: dict[RatingFormat, FormatPeaksOut] = Field(
        description=(
            "The player's peaks keyed by rating format. " + _NO_PEAK + " "
            "singles and doubles are the two official OPEN ratings. "
            "mixed_doubles, doubles_men, and doubles_women are category stats, "
            "not official OPEN ratings (official is false). Anyone but the "
            "player gets the category stats only while the player's gender "
            "division setting shows them the division. A missing category may "
            "also be one the viewer may not see, so say nothing about it."
        )
    )


def _replay_out(replay: PeakReplay | None) -> ReplayProvenanceOut | None:
    return None if replay is None else ReplayProvenanceOut(**asdict(replay))


def _peak_out(
    peak: Peak, rating_format: RatingFormat, replay: PeakReplay
) -> PeakRatingOut:
    return PeakRatingOut(
        rating=shown_rating(peak.rating, replay.params_version),
        reliability=peak.reliability,
        spec_version=replay.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        official=rating_format in OFFICIAL_RATING_FORMATS,
        reached_on=peak.reached_on,
    )


def player_peak_ratings_out(code: str, found: PeakRatings) -> PlayerPeakRatingsOut:
    """The answer for the player ``code`` names, from peaks already read as
    their viewer may see them."""
    peaks: dict[RatingFormat, FormatPeaksOut] = {}
    # No replay means no peak.
    if found.replay is not None:
        for key, values in found.formats.items():
            window_peak = values.window_peak
            peaks[key] = FormatPeaksOut(
                window_peak=(
                    None
                    if window_peak is None
                    else _peak_out(window_peak, key, found.replay)
                ),
                lifetime_high=_peak_out(values.lifetime_high, key, found.replay),
            )
    return PlayerPeakRatingsOut(
        code=code,
        demonstration=DEMONSTRATION_RATINGS,
        window_days=found.window_days,
        window_start=found.window_start,
        minimum_reliability=found.minimum_reliability,
        replay=_replay_out(found.replay),
        peaks=peaks,
    )


class RatingHistoryItemOut(Schema):
    """One change to a player's rating in one rating format.

    ``kind`` says what caused it: a live update from one match, a replay of
    the ledger, or its removal by a replay that no longer produces it (the
    values are then the ones removed). A live update names its match and
    the change it made; a replay or removed row names neither. The OPEN
    standard requires any app
    that shows an OPEN rating to show its reliability next to it. No OPEN rating
    is live yet, so every rating carries ``demonstration: true`` and can change.
    """

    rating_format: RatingFormat
    kind: RatingChangeKind
    rating: float = Field(description=_RATING_AFTER)
    reliability: float = Field(description=_RELIABILITY)
    reliability_level: ReliabilityLevel = Field(description=_RELIABILITY_LEVEL)
    provisional: bool = Field(description=_PROVISIONAL)
    established: bool = Field(description=_ESTABLISHED)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    official: bool = Field(description=_OFFICIAL)
    recorded_at: datetime = Field(description="When the change was recorded.")
    match: str | None = Field(
        description=(
            "The OPEN Code of the match behind a live update. Null for a "
            "replay or removed row. The player sees it on their own history, "
            "except in a preview with view_as, which answers as anyone else. "
            "Anyone else sees it only for a live update from a singles match "
            "that is confirmed now, while the opponent's Account is active; "
            "otherwise it is null. A doubles match's code is never shown to "
            "anyone else."
        )
    )
    delta: float | None = Field(description=_DELTA)


def reliability_path_out(state: RatingState) -> ReliabilityPathOut | None:
    """``state``'s stored reliability path, with its own engine version.

    None for a rating stored before the path (ADR 0163).
    """
    if state.reliability_path is None:
        return None
    return ReliabilityPathOut(
        **state.reliability_path, engine_version=state.engine_version
    )


def rating_out(state: RatingState, *, own: bool) -> RatingOut:
    """``state`` as a rating. ``own`` is True when the viewer is the player.

    Another viewer gets ``matches_played``, ``last_played``, and
    ``reliability_path`` only on ``SHARED_KEYS`` (singles and doubles): on a
    doubles category they could be tied to the player's matches and reveal
    each match's category, so the other players' gender divisions (ADR
    0024, ADR 0073, ADR 0163).
    """
    shown = own or state.rating_format in SHARED_KEYS
    return RatingOut(
        rating=shown_rating(state.rating, state.params_version),
        reliability=state.reliability,
        reliability_level=reliability_level(
            state.reliability, established=state.established
        ),
        reliability_path=reliability_path_out(state) if shown else None,
        provisional=state.provisional,
        established=state.established,
        spec_version=state.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        official=state.rating_format in OFFICIAL_RATING_FORMATS,
        updated_at=state.updated_at,
        matches_played=state.matches_played if shown else None,
        last_played=state.last_played if shown else None,
    )


def lookup_rating_out(
    state: RatingState, *, own: bool, percentile: int | None
) -> LookupRatingOut:
    """``state`` as a lookup rating, with the ``percentile`` it shows.

    The same values as ``rating_out``; the caller passes the percentile
    from ``apps.ratings.percentiles.with_shown_percentile``.
    """
    return LookupRatingOut(
        **rating_out(state, own=own).model_dump(), percentile=percentile
    )


# The partner batch lookup's limit and fixed refusals (#83). No message
# repeats a submitted value.
PARTNER_RATINGS_MAX: Final = 100
PARTNER_RATINGS_TOO_MANY_MESSAGE: Final = (
    f"Enter at most {PARTNER_RATINGS_MAX} players and platform player IDs in total."
)
# The longest platform player ID, in ASCII characters that need no percent
# encoding, of which 100 still fit gunicorn's request line limit
# (``REQUEST_LINE_MAX``, 8190 bytes) in a GET of the lookup with
# ``organizer`` and ``include_peaks=true`` given. 100 OPEN Codes always fit. A test pins it.
PARTNER_RATINGS_GET_ID_LENGTH: Final = 61
PARTNER_RATINGS_NONE_MESSAGE: Final = "Enter at least one player or platform player ID."
PARTNER_RATINGS_ORGANIZER_MISSING_MESSAGE: Final = (
    "Name the organizer whose platform player IDs these are."
)
PARTNER_RATINGS_ORGANIZER_MESSAGE: Final = (
    "Name an organizer, by its OPEN Code, that owns or granted your application."
)


def partner_ratings_count_problem(total: int) -> tuple[str, str] | None:
    """The error code and fixed text for a batch of ``total`` values, or
    None when the count is allowed: one value at least, at most
    ``PARTNER_RATINGS_MAX``, repeats counted."""
    if total == 0:
        return "too_short", PARTNER_RATINGS_NONE_MESSAGE
    if total > PARTNER_RATINGS_MAX:
        return "too_long", PARTNER_RATINGS_TOO_MANY_MESSAGE
    return None


_LOOKUP_PLAYER = (
    "Players' OPEN Codes. Up to "
    f"{PARTNER_RATINGS_MAX} `player` and `platform_player_id` values in "
    "total, repeats counted. Any case, spaces, and hyphens are accepted."
)
_LOOKUP_PLATFORM_PLAYER_ID = (
    "Your own platform player IDs, linked to OPEN players by the players "
    "through Log in with OPEN, or by the organizer you name in `organizer` "
    "(a link a player's own replaced never counts). Up to "
    f"{PARTNER_RATINGS_MAX} `player` and "
    "`platform_player_id` values in total, repeats counted."
)
_LOOKUP_ORGANIZER = (
    "The OPEN Code of the organizer whose links your platform player IDs "
    "use. It must own or have granted your application. Required with "
    "`platform_player_id`. It is checked whenever it is sent, also with "
    "OPEN Codes only."
)
LOOKUP_INCLUDE_PEAKS: Final = (
    "Send true to get each found player's peak ratings too, in "
    "`peak_ratings`: their highest singles and doubles ratings, in the peak "
    "window and ever, from matches after which their reliability was "
    "`minimum_reliability` or more. A new match can take up to about a week "
    "to count in them, so read `ratings` too. False by default."
)


class PartnerRatingsLookupIn(Schema):
    """The values of a partner's batch rating lookup, sent in a JSON body.

    The count is checked before any value, so a body with too many values
    is refused without reading each one. A list sent as null counts as
    empty. An unknown key is refused. No message repeats a value.
    """

    model_config = ConfigDict(extra="forbid")

    player: list[str] = Field(
        default_factory=list,
        description=_LOOKUP_PLAYER,
        json_schema_extra={"maxItems": PARTNER_RATINGS_MAX},
    )
    platform_player_id: list[PlatformPlayerId] = Field(
        default_factory=list,
        description=_LOOKUP_PLATFORM_PLAYER_ID,
        json_schema_extra={"maxItems": PARTNER_RATINGS_MAX},
    )
    organizer: str | None = Field(default=None, description=_LOOKUP_ORGANIZER)
    include_peaks: bool = Field(default=False, description=LOOKUP_INCLUDE_PEAKS)

    @model_validator(mode="before")
    @classmethod
    def _count(cls, data: object) -> object:
        # ninja hands a Schema its input wrapped in a DjangoGetter.
        raw = data._obj if isinstance(data, DjangoGetter) else data
        if not isinstance(raw, dict):
            return data
        total = sum(
            len(value)
            for value in (raw.get("player"), raw.get("platform_player_id"))
            if isinstance(value, list)
        )
        problem = partner_ratings_count_problem(total)
        if problem is not None:
            raise PydanticCustomError(*problem)
        return data

    @field_validator("player", "platform_player_id", mode="before")
    @classmethod
    def _null_is_empty(cls, value: object) -> object:
        return [] if value is None else value

    @field_validator("organizer", mode="before")
    @classmethod
    def _organizer_text(cls, value: object) -> object:
        # Anything but text gets the one organizer refusal, never the
        # type error, so the answer is the same as for a malformed code.
        if value is not None and not isinstance(value, str):
            raise PydanticCustomError("invalid", PARTNER_RATINGS_ORGANIZER_MESSAGE)
        return value


class PartnerPeakRatingOut(Schema):
    """One peak of a player, for a partner: the rating right after one match,
    as it is shown, with its reliability.

    It never says which match, or when it was played. The OPEN standard
    requires any app that shows an OPEN rating to show its reliability next
    to it. No OPEN rating is live yet, so every rating carries
    ``demonstration: true`` and can change.
    """

    rating: float = Field(description=_RATING)
    reliability: float = Field(description=_PEAK_RELIABILITY)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: bool = Field(description=_PARTNER_DEMONSTRATION)
    official: bool = Field(description=_PARTNER_OFFICIAL)


class PartnerFormatPeaksOut(Schema):
    """A player's two peaks in singles or doubles, for a partner.

    A match counts for both when it left the player with a reliability of
    ``minimum_reliability`` or more. A voided or corrected match never does.
    """

    window_peak: PartnerPeakRatingOut | None = Field(description=_WINDOW_PEAK)
    lifetime_high: PartnerPeakRatingOut = Field(description=_LIFETIME_HIGH)


class PartnerPeakRatingsOut(Schema):
    """A player's singles and doubles peak ratings, for a partner.

    No OPEN rating is live yet, so every rating carries ``demonstration: true``
    and can change.
    """

    demonstration: bool = Field(description=_PARTNER_DEMONSTRATION)
    window_days: int = Field(description=_WINDOW_DAYS)
    window_start: date = Field(description=_WINDOW_START)
    minimum_reliability: float = Field(description=_MINIMUM_RELIABILITY)
    replay: ReplayProvenanceOut | None = Field(description=_PEAK_REPLAY)
    peaks: dict[RatingFormat, PartnerFormatPeaksOut] = Field(
        description=(
            "The player's singles and doubles peaks keyed by rating format. "
            + _NO_PEAK
            + " A mixed, "
            "men's, or women's doubles category stat is never shown: it would "
            "name the player's gender division."
        )
    )


def _partner_peak_out(peak: Peak, replay: PeakReplay) -> PartnerPeakRatingOut:
    return PartnerPeakRatingOut(
        rating=shown_rating(peak.rating, replay.params_version),
        reliability=peak.reliability,
        spec_version=replay.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        # A partner's peaks are read in ``SHARED_KEYS`` only.
        official=True,
    )


def partner_peak_ratings_out(found: PeakRatings) -> PartnerPeakRatingsOut:
    """One found player's peaks, from ``apps.ratings.peaks.partner_peaks()``."""
    peaks: dict[RatingFormat, PartnerFormatPeaksOut] = {}
    # No replay means no peak.
    if found.replay is not None:
        for key, values in found.formats.items():
            window_peak = values.window_peak
            peaks[key] = PartnerFormatPeaksOut(
                window_peak=(
                    None
                    if window_peak is None
                    else _partner_peak_out(window_peak, found.replay)
                ),
                lifetime_high=_partner_peak_out(values.lifetime_high, found.replay),
            )
    return PartnerPeakRatingsOut(
        demonstration=DEMONSTRATION_RATINGS,
        window_days=found.window_days,
        window_start=found.window_start,
        minimum_reliability=found.minimum_reliability,
        replay=_replay_out(found.replay),
        peaks=peaks,
    )


class PartnerRatingResultOut(Schema):
    """One value of a partner's batch rating lookup, and what it found.

    A player who is unknown, and a player OPEN does not share with
    partners, are both answered with ``found`` false and nothing else,
    so the answer never says why. The OPEN standard requires any app that
    shows an OPEN rating to show its reliability next to it.
    """

    player: str | None = Field(
        description="The OPEN Code as you sent it, or null for a platform player ID."
    )
    platform_player_id: str | None = Field(
        description="The platform player ID as you sent it, or null for an OPEN Code."
    )
    found: bool = Field(
        description=(
            "True when OPEN shares this player's ratings with partners. False "
            "for an unknown player and for any player it does not share, "
            "without saying why."
        )
    )
    code: str | None = Field(
        description="The player's OPEN Code, or null when not found."
    )
    profile_url: str | None = Field(
        description="The player's public profile page, or null when not found."
    )
    ratings: dict[RatingFormat, RatingOut] = Field(
        description=(
            "The player's singles and doubles ratings keyed by rating format. "
            "Only the formats the player has a rating in appear; empty when "
            "none or when not found. Both are official OPEN ratings, so each "
            "has official true. A mixed, men's, or women's doubles category "
            "stat is never shown: it would name the player's gender division."
        )
    )
    peak_ratings: PartnerPeakRatingsOut | None = Field(
        description=(
            "The player's singles and doubles peak ratings. Null unless you "
            "send `include_peaks`, and null when not found."
        )
    )


class PartnerRatingsOut(Schema):
    """A partner's batch rating lookup: one result per value sent.

    The results are in request order: every ``player`` value first, then
    every ``platform_player_id`` value. No OPEN rating is live yet, so every
    rating carries ``demonstration: true`` and can change.
    """

    demonstration: bool = Field(description=_PARTNER_DEMONSTRATION)
    results: list[PartnerRatingResultOut]


class PartnerRatingHistoryItemOut(Schema):
    """One change to a player's singles or doubles rating, for a partner.

    ``kind`` says what caused it: a live update from one match, a replay of
    the ledger, or its removal by a replay that no longer produces it (the
    values are then the ones removed). A live update gives the change it
    made; no item names a match. The OPEN standard requires any app that
    shows an OPEN rating to show its reliability next to it. No OPEN rating is
    live yet, so every rating carries ``demonstration: true`` and can change.
    """

    rating_format: RatingFormat
    kind: RatingChangeKind
    rating: float = Field(description=_RATING_AFTER)
    reliability: float = Field(description=_RELIABILITY)
    reliability_level: ReliabilityLevel = Field(description=_RELIABILITY_LEVEL)
    provisional: bool = Field(description=_PROVISIONAL)
    established: bool = Field(description=_ESTABLISHED)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: bool = Field(description=_PARTNER_DEMONSTRATION)
    official: bool = Field(description=_PARTNER_OFFICIAL)
    recorded_at: datetime = Field(description="When the change was recorded.")
    delta: float | None = Field(description=_DELTA)


def partner_rating_history_item_out(row: RatingHistory) -> PartnerRatingHistoryItemOut:
    """``row`` as a partner's item, with no match. ``with_rating_before()``
    read it."""
    return PartnerRatingHistoryItemOut(
        rating_format=RatingFormat(row.rating_format),
        kind=RatingChangeKind(row.kind),
        rating=shown_rating(row.rating, row.params_version),
        reliability=row.reliability,
        reliability_level=reliability_level(
            row.reliability, established=row.established
        ),
        provisional=row.provisional,
        established=row.established,
        spec_version=row.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        official=row.rating_format in OFFICIAL_RATING_FORMATS,
        recorded_at=row.created_at,
        delta=shown_history_change(row),
    )


def rating_history_item_out(
    row: RatingHistory, *, match: str | None
) -> RatingHistoryItemOut:
    """``row``, which ``with_rating_before()`` read, as an item. ``match`` is
    the match code the viewer may see."""
    return RatingHistoryItemOut(
        rating_format=RatingFormat(row.rating_format),
        kind=RatingChangeKind(row.kind),
        rating=shown_rating(row.rating, row.params_version),
        reliability=row.reliability,
        reliability_level=reliability_level(
            row.reliability, established=row.established
        ),
        provisional=row.provisional,
        established=row.established,
        spec_version=row.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        official=row.rating_format in OFFICIAL_RATING_FORMATS,
        recorded_at=row.created_at,
        match=match,
        delta=shown_history_change(row),
    )


class StoredRatingOut(Schema):
    """A player's rating at one time, as it is shown, with its reliability.

    The OPEN standard requires any app that shows an OPEN rating to show
    its reliability next to it.
    """

    rating: float = Field(description=_RATING)
    reliability: float = Field(description=_RELIABILITY)
    reliability_level: ReliabilityLevel = Field(description=_RELIABILITY_LEVEL)
    provisional: bool = Field(description=_PROVISIONAL)
    established: bool = Field(description=_ESTABLISHED)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    official: bool = Field(description=_OFFICIAL)
    recorded_at: datetime = Field(
        description="When the rating was recorded. It can be after the year "
        "or month ends, because a recalculation records the rating again."
    )


class YearRatingOut(Schema):
    """Your rating before and after one year, in one official rating.

    Both are the ratings stored then, as they are shown. OPEN gives no
    difference between them.
    """

    rating_format: OfficialRatingFormat = Field(
        description="The official rating: singles or doubles."
    )
    first_rated: bool = Field(
        description="True when OPEN has no rating of yours in this format from "
        "before the year, or only one from matches that no longer count. "
        "before is then your first rating of the year."
    )
    before: StoredRatingOut | None = Field(
        description="The last rating from matches played before the year, or "
        "your first rating of the year when first_rated is true. Null when "
        "that first rating is also the one in after, and when this rating is "
        "from another parameter set than the one in after, because the two "
        "are in different units."
    )
    after: StoredRatingOut = Field(
        description="The last rating recorded while your latest rated match "
        "was in the year. A match confirmed late, after a match of a later "
        "year was rated, is not in it."
    )


class MonthRatingOut(Schema):
    """Your rating before and after one month, in one official rating.

    Both are the ratings stored then, as they are shown. OPEN gives no
    difference between them.
    """

    rating_format: OfficialRatingFormat = Field(
        description="The official rating: singles or doubles."
    )
    first_rated: bool = Field(
        description="True when OPEN has no rating of yours in this format from "
        "before the month, or only one from matches that no longer count. "
        "before is then your first rating of the month."
    )
    before: StoredRatingOut | None = Field(
        description="The last rating from matches played before the month, or "
        "your first rating of the month when first_rated is true. Null when "
        "that first rating is also the one in after, and when this rating is "
        "from another parameter set than the one in after, because the two "
        "are in different units."
    )
    after: StoredRatingOut = Field(
        description="The last rating recorded while your latest rated match "
        "was in the month. A match confirmed late, after a match of a later "
        "month was rated, is not in it."
    )


def stored_rating_out(row: RatingHistory) -> StoredRatingOut:
    """``row``'s rating."""
    return StoredRatingOut(
        rating=shown_rating(row.rating, row.params_version),
        reliability=row.reliability,
        reliability_level=reliability_level(
            row.reliability, established=row.established
        ),
        provisional=row.provisional,
        established=row.established,
        spec_version=row.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        official=row.rating_format in OFFICIAL_RATING_FORMATS,
        recorded_at=row.created_at,
    )


def year_rating_out(found: YearRating) -> YearRatingOut:
    return YearRatingOut(
        rating_format=OfficialRatingFormat(found.rating_format),
        first_rated=found.first_rated,
        before=None if found.before is None else stored_rating_out(found.before),
        after=stored_rating_out(found.after),
    )


def month_rating_out(found: YearRating) -> MonthRatingOut:
    return MonthRatingOut(
        rating_format=OfficialRatingFormat(found.rating_format),
        first_rated=found.first_rated,
        before=None if found.before is None else stored_rating_out(found.before),
        after=stored_rating_out(found.after),
    )


class MatchRatingChangeOut(Schema):
    """The change one match made to a player's rating (issue #465).

    On a player's match list it is the listed player's change, and on the
    signed-in player's own matches it is theirs. It is the change in
    ``singles`` or overall ``doubles``. The player gets the one from OPEN's newest calculation of
    the match. Anyone else gets the one from the live update that first
    rated it, as the rating history shows it, so the two can see different
    numbers for one match. No OPEN rating is live yet, so every change carries
    ``demonstration: true`` and is not final.
    """

    delta: float = Field(
        description=(
            "The change the match made to the player's rating, in singles or "
            f"overall doubles. {SHOWN_CHANGE} For the player it is from "
            "the newest calculation of the match, so it can move when OPEN "
            "recalculates ratings, for example after a late match, a "
            "correction, or a void. For anyone else it is the delta in the "
            "player's rating history, from when the match was first rated, "
            "which does not move, so the two can differ. A change of 0 is "
            "sent as 0, never as null."
        )
    )
    provisional: bool = Field(
        description=(
            "True when the change comes from a live update, false when it "
            "comes from a replay of the ledger. For the player, a true one can "
            "still change at the next replay, and a later replay can change a "
            "false one after other matches change. Anyone else always gets the "
            "live update's change, so for them it stays true after a replay."
        )
    )
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)


def match_rating_change_out(change: MatchRatingChange) -> MatchRatingChangeOut:
    return MatchRatingChangeOut(
        delta=change.delta,
        provisional=change.provisional,
        demonstration=DEMONSTRATION_RATINGS,
    )


_AVERAGE_RATING = (
    "The plain mean of the current ratings, as shown, in this rating format, of the "
    "{who} in the player's counted matches, one value per match and player. "
    "Only ratings the viewer may see count. Null when none counts, and "
    "always null for singles."
)
_AVERAGE_RELIABILITY = (
    "The plain mean of the OPEN-earned reliability, 0 to 100, of the same "
    "{who} whose ratings make the rating mean. Null exactly when that mean is "
    "null. The OPEN standard requires any app that shows an OPEN rating to "
    "show its reliability next to it."
)


class FormatStatsOut(Schema):
    """A player's stats in one rating format, from counted matches only.

    Counts, sums, and plain means of the stored game scores, and plain
    means of other players' current ratings as shown, each with the mean
    reliability of the same players: the OPEN standard requires any app
    that shows an OPEN rating to show its reliability next to it. No OPEN rating
    is live yet, so every rating carries ``demonstration: true`` and can change.
    """

    matches_played: int = Field(description="Counted matches played.")
    wins: int = Field(description="Matches the player's team won more games in.")
    losses: int = Field(description="Matches the other team won more games in.")
    games_played: int = Field(description="Games played in those matches.")
    points_won: int = Field(description="Points the player's team scored.")
    points_lost: int = Field(description="Points the other team scored.")
    average_points_won_per_game: float | None = Field(
        description="Points won divided by games played. Null with no game."
    )
    average_points_lost_per_game: float | None = Field(
        description="Points lost divided by games played. Null with no game."
    )
    points_won_percentage: float | None = Field(
        description=(
            "100 times points won divided by all points played. Null with no point."
        )
    )
    average_partner_rating: float | None = Field(
        description=_AVERAGE_RATING.format(who="partners")
    )
    average_opponent_rating: float | None = Field(
        description=_AVERAGE_RATING.format(who="opponents")
    )
    average_partner_reliability: float | None = Field(
        description=_AVERAGE_RELIABILITY.format(who="partners")
    )
    average_opponent_reliability: float | None = Field(
        description=_AVERAGE_RELIABILITY.format(who="opponents")
    )
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)


class PlayerStatsOut(Schema):
    """A player's stats, one entry per rating format with a counted match.

    A doubles match counts under its own rating format and under overall
    doubles. Another player gets only ``singles`` and ``doubles``: mixed,
    men's, and women's doubles name the players' gender divisions. No OPEN
    rating is live yet, so every rating carries ``demonstration: true`` and can
    change.
    """

    code: str = Field(description="The player's OPEN Code.")
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    stats: dict[RatingFormat, FormatStatsOut] = Field(
        description=(
            "The player's stats keyed by rating format. Only the formats with "
            "a counted match appear; empty when none. singles and doubles are "
            "the two official OPEN ratings; mixed_doubles, doubles_men, and "
            "doubles_women entries are category stats."
        )
    )


def format_stats_out(found: FormatStats) -> FormatStatsOut:
    return FormatStatsOut(
        matches_played=found.matches_played,
        wins=found.wins,
        losses=found.losses,
        games_played=found.games_played,
        points_won=found.points_won,
        points_lost=found.points_lost,
        average_points_won_per_game=found.average_points_won_per_game,
        average_points_lost_per_game=found.average_points_lost_per_game,
        points_won_percentage=found.points_won_percentage,
        average_partner_rating=found.average_partner_rating,
        average_opponent_rating=found.average_opponent_rating,
        average_partner_reliability=found.average_partner_reliability,
        average_opponent_reliability=found.average_opponent_reliability,
        demonstration=DEMONSTRATION_RATINGS,
    )


_RECORD_MATCHES = "Counted matches played."
_RECORD_WINS = "Matches the player's team won more games in."
_RECORD_LOSSES = "Matches the other team won more games in."


class RecordOut(Schema):
    """A record from counted matches only, from the player's side.

    A match with equal games won, or no game, counts as played but is
    neither a win nor a loss.
    """

    matches_played: int = Field(description=_RECORD_MATCHES)
    wins: int = Field(description=_RECORD_WINS)
    losses: int = Field(description=_RECORD_LOSSES)


class PartnershipVersusExpectedOut(Schema):
    """Your results with one partner against what the rating engine expected.

    These are your team's results in matches you played together. It does
    not rate you or your partner. Every value rests on ratings that are not
    final: no OPEN rating is live yet.
    """

    matches_compared: int = Field(
        ge=0,
        description="How many of your counted doubles matches together can be compared.",
    )
    matches_left_out: int = Field(
        ge=0,
        description="Your other counted doubles matches together: the "
        "comparison is not worked out yet, the engine did not count the "
        "match, or a player in it has an inactive account. It does not say "
        "which. With matches_compared it adds up to matches_played.",
    )
    minimum: int = Field(
        description="How many compared matches it takes for an average."
    )
    needed: int = Field(ge=0, description="How many more it takes: 0 once it is met.")
    average_difference: float | None = Field(
        description="The plain mean, over the matches compared, of the share of "
        "the points the engine rated your team on minus the share it expected "
        "your team to win. Above 0, your team did better than the ratings "
        "predicted. Null under the minimum."
    )
    provisional: bool = Field(
        description="True when any match compared has values from the update "
        "made when it was confirmed, not yet from a replay of the ledger. They "
        "can change at the next replay."
    )
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)


class PartnerRecordOut(Schema):
    """The player's record with one partner, in counted doubles matches.

    Every doubles match counts, whatever its rating format.
    """

    partner: ParticipantOut = Field(
        description=(
            "The partner. Every partner whose Account is inactive is merged "
            "into one item with a null code, listed last. It is named "
            '"Deleted player" when all of those accounts were deleted, else '
            '"Inactive player".'
        )
    )
    matches_played: int = Field(description=_RECORD_MATCHES)
    wins: int = Field(description=_RECORD_WINS)
    losses: int = Field(description=_RECORD_LOSSES)
    versus_expected: PartnershipVersusExpectedOut | None = Field(
        default=None,
        description=(
            "Your team's results with this partner against what the rating "
            "engine expected. Only in your own list: left out of anyone "
            "else's, and of a preview with view_as. Null on the item with a "
            "null code."
        ),
    )


class PlayerPartnerStatsOut(Schema):
    """A player's record with each partner in counted doubles matches."""

    code: str = Field(description="The player's OPEN Code.")
    partners: list[PartnerRecordOut] = Field(
        description=(
            "One item per partner, most matches first, then most wins, then "
            "by the partner's OPEN Code; the item with a null code last. Empty "
            "when the player has no counted doubles match."
        )
    )


class HeadToHeadOut(Schema):
    """A player's record against one opponent, from the player's side.

    Counts counted matches where the two were on opposite teams. Doubles
    is overall doubles only: mixed, men's, and women's doubles name the
    players' gender divisions.
    """

    code: str = Field(description="The player's OPEN Code.")
    opponent: ParticipantOut = Field(description="The opponent.")
    overall: RecordOut = Field(description="Every counted match between the two.")
    singles: RecordOut = Field(description="Their counted singles matches.")
    doubles: RecordOut = Field(
        description="Their counted doubles matches, in every rating format."
    )


def record_out(found: RecordCounts) -> RecordOut:
    return RecordOut(
        matches_played=found.matches_played, wins=found.wins, losses=found.losses
    )


def partner_record_out(
    found: PartnerRecord, *, versus_expected: bool
) -> PartnerRecordOut:
    """``found`` as the API sends it.

    ``versus_expected`` is only for the player's own answer. Without it the
    field stays unset, so an answer sent with ``exclude_unset`` has no key.
    """
    item = PartnerRecordOut(
        partner=ParticipantOut(code=found.code, display_name=found.display_name),
        matches_played=found.record.matches_played,
        wins=found.record.wins,
        losses=found.record.losses,
    )
    if versus_expected:
        item.versus_expected = _partnership_out(found.versus_expected)
    return item


def _partnership_out(
    found: Performance | None,
) -> PartnershipVersusExpectedOut | None:
    if found is None:
        return None
    return PartnershipVersusExpectedOut(
        matches_compared=len(found.matches),
        matches_left_out=found.left_out,
        minimum=PERFORMANCE_MINIMUM,
        needed=found.needed,
        average_difference=found.average_difference,
        provisional=found.provisional,
        demonstration=DEMONSTRATION_RATINGS,
    )


def head_to_head_out(
    code: str, opponent: ParticipantOut, found: HeadToHead
) -> HeadToHeadOut:
    return HeadToHeadOut(
        code=code,
        opponent=opponent,
        overall=record_out(found.overall),
        singles=record_out(found.singles),
        doubles=record_out(found.doubles),
    )


class PerformanceQuery(Schema):
    """The match format, and the dates played, both included."""

    format: MatchFormat = Field(
        description="singles or doubles. Doubles covers every doubles match: "
        "mixed, men's, and women's included, compared in overall doubles."
    )
    start_date: date | None = Field(
        None,
        description="The first day played. Left out, the range is the "
        f"{ACTIVITY_MAX_DAYS} days up to end_date.",
    )
    end_date: date | None = Field(
        None,
        description="The last day played. Left out, it is the latest date it "
        "is now anywhere on Earth, which can be a day ahead of yours.",
    )


class MatchPerformanceOut(Schema):
    """One of your matches, with the expected and the actual share of points.

    Every value is from your own team's side. They come from the rating
    engine, which is a demonstration package.
    """

    code: str = Field(description="The match's OPEN Code.")
    played_on: date = Field(description="The date played, as recorded.")
    expected_share: float = Field(
        ge=0,
        le=1,
        description="The share of the match's points the engine expected your "
        "team to win, 0 to 1, from the ratings each player had just before "
        "the match. Those are the ratings as the newest recalculation has "
        "them, so this can change for a past match. A player new to OPEN "
        "counts with the starting rating.",
    )
    actual_share: float = Field(
        ge=0,
        le=1,
        description="The share of the match's points the engine rated your team "
        "on, 0 to 1.",
    )
    difference: float = Field(
        description="actual_share minus expected_share. Above 0, your team did "
        "better than the ratings predicted."
    )
    provisional: bool = Field(
        description="True when the values come from the update made when the "
        "match was confirmed, not yet from a replay of the ledger. They can "
        "change at the next replay."
    )


class PlayerPerformanceOut(Schema):
    """Your results against what your rating predicted, in one format.

    Every value rests on ratings that are not final: no OPEN rating is live yet.
    """

    code: str = Field(description="Your OPEN Code.")
    format: MatchFormat = Field(description="The match format asked for.")
    start_date: date = Field(description="The first day covered.")
    end_date: date = Field(description="The last day covered.")
    matches: list[MatchPerformanceOut] = Field(
        description="Your matches that count toward ratings and can be "
        "compared, oldest first, in the order they were played."
    )
    matches_compared: int = Field(ge=0, description="How many matches are listed.")
    matches_left_out: int = Field(
        ge=0,
        description="Matches in the range that count toward ratings and are "
        "not listed: the comparison is not worked out yet, the engine did "
        "not count the match, or a player in it has an inactive account. It "
        "does not say which.",
    )
    minimum: int = Field(
        description="How many compared matches it takes for an average."
    )
    needed: int = Field(ge=0, description="How many more it takes: 0 once it is met.")
    average_difference: float | None = Field(
        description="The plain mean of the listed differences. Null under the minimum."
    )
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)


def player_performance_out(
    code: str, match_format: MatchFormat, asked: ActivityRange, found: Performance
) -> PlayerPerformanceOut:
    return PlayerPerformanceOut(
        code=code,
        format=match_format,
        start_date=asked.start,
        end_date=asked.end,
        matches=[
            MatchPerformanceOut(
                code=match.code,
                played_on=match.played_on,
                expected_share=match.expected_share,
                actual_share=match.actual_share,
                difference=match.difference,
                provisional=match.provisional,
            )
            for match in found.matches
        ],
        matches_compared=len(found.matches),
        matches_left_out=found.left_out,
        minimum=PERFORMANCE_MINIMUM,
        needed=found.needed,
        average_difference=found.average_difference,
        demonstration=DEMONSTRATION_RATINGS,
    )


class RatingStatusOut(Schema):
    """Whether ratings are keeping up with confirmed matches.

    Times, an age, and versions only: no rating, no player, match, club, or
    event code. For the public status page.
    """

    status: Literal["ok", "delayed"] = Field(
        description=(
            "delayed when the oldest confirmed match or ledger change not yet "
            "in ratings has waited longer than the threshold; ok otherwise, "
            "including when nothing is waiting."
        )
    )
    last_rating_update_at: datetime | None = Field(
        description=(
            "When ratings were last updated, by a live update or a replay. "
            "Null before the first update."
        )
    )
    oldest_pending_age_seconds: int | None = Field(
        description=(
            "How long, in seconds, the oldest confirmed match or ledger change "
            "not yet in ratings has waited. Null when nothing is waiting."
        )
    )
    spec_version: str = Field(description="The rating spec in use." + _PILOT_SPEC)
    engine_version: str = Field(
        description=(
            "The version of the rating engine installed now, which computes new "
            "rating changes. Ratings computed before an engine upgrade keep their "
            "own engine version until the next recompute."
        )
    )
    last_replay_as_of: date | None = Field(
        description=(
            "The as-of date of the last full replay of the ledger. Null before "
            "the first replay."
        )
    )
    last_replay_config_version: str | None = Field(
        description=(
            "The engine config version of the last full replay. Null before "
            "the first replay."
        )
    )


# Player rankings (issue #259, ADR 0074; leaving them, #322, ADR 0077).

_AREA_MAX_LENGTH = 100
_RANKING_NOTE = (
    "Ratings are provisional between replays of the ledger: each entry's "
    "provisional says whether its rating holds live updates not yet "
    "replayed, and a page can shift while live updates and replays land. "
    "The OPEN standard requires any app that shows an OPEN rating to show "
    "its reliability next to it. No OPEN rating is live yet, so every "
    "rating carries demonstration: true and can change."
)


def _area_text(value: object) -> object:
    """Strip a region or city, with fixed messages only (never the value)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise PydanticCustomError("string_type", "Enter the area as text.")
    text = value.strip()
    # Postgres refuses a NUL in a query parameter, which would be a 500.
    if has_refused_character(text):
        raise PydanticCustomError(
            "invalid_characters", "The area has a character not allowed."
        )
    if not text:
        raise PydanticCustomError("blank", "Enter the area, or leave it out.")
    if len(text) > _AREA_MAX_LENGTH:
        raise PydanticCustomError(
            "too_long", f"Enter at most {_AREA_MAX_LENGTH} characters."
        )
    return text


AreaText = Annotated[
    str | None,
    BeforeValidator(_area_text),
    Field(json_schema_extra={"minLength": 1, "maxLength": _AREA_MAX_LENGTH}),
]


class ClubRankingQuery(Schema):
    """Which rating to rank, and which page: what every ranking takes."""

    rating_format: OfficialRatingFormat = Field(
        description="The official rating to rank: singles or doubles. Only "
        "the two official OPEN ratings have rankings; mixed, men's, and "
        "women's doubles are category stats and have none. Ratings in "
        "different formats are not compared."
    )
    limit: int | None = Field(
        None,
        ge=1,
        description="How many entries to return: 1 to the page size (25 by "
        "default), which is also what leaving it out gives.",
    )
    offset: int = Field(
        0,
        ge=0,
        validate_default=True,
        description="How many entries to skip. offset plus limit may not pass "
        "the ranking's depth (100 by default): no ranking lists more.",
    )

    @field_validator("limit")
    @classmethod
    def _limit_within_page(cls, value: int | None) -> int | None:
        if value is not None and value > settings.RANKING_PAGE_SIZE:
            raise PydanticCustomError(
                "too_large", "Ask for at most the page size of entries."
            )
        return value

    @field_validator("offset")
    @classmethod
    def _within_depth(cls, value: int, info: ValidationInfo) -> int:
        limit = info.data.get("limit") or settings.RANKING_PAGE_SIZE
        if value + limit > settings.RANKING_DEPTH:
            raise PydanticCustomError(
                "too_deep", "offset plus limit passes the ranking's depth."
            )
        return value

    def page_size(self) -> int:
        """``limit``, or the page size when none is given."""
        return self.limit or settings.RANKING_PAGE_SIZE


class RankingQuery(ClubRankingQuery):
    """Which ranking, which area, and which page."""

    region: AreaText = Field(
        None,
        description="Only players whose region is this, ignoring case and "
        "spaces at each end, and who show their city and region to signed-in "
        "players. Leave it out for the ranking with no area.",
    )
    city: AreaText = Field(
        None,
        description="Only players whose city is this too, matched like the "
        "region. Needs region.",
    )

    @field_validator("city")
    @classmethod
    def _city_needs_region(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and info.data.get("region") is None:
            raise PydanticCustomError("region_required", "Give a region with the city.")
        return value

    def area(self) -> Area | None:
        """The area filter, or None for the ranking with no area."""
        if self.region is None:
            return None
        return Area(region=self.region, city=self.city)


class RankingEntryOut(Schema):
    """One player's place in a ranking, with the rating and its reliability."""

    rank: int = Field(
        description="The player's place among the players this ranking may "
        "show, not among all rated players. Exactly equal ratings share a "
        "rank (1, 2, 2, 4)."
    )
    code: str = Field(description="The player's OPEN Code.")
    display_name: str = Field(description="The player's display name.")
    rating: float = Field(description=_RATING)
    reliability: float = Field(description=_RELIABILITY)
    reliability_level: ReliabilityLevel = Field(description=_RELIABILITY_LEVEL)
    established: bool = Field(description=_ESTABLISHED)
    provisional: bool = Field(description=_PROVISIONAL)
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)


_RANKED_FORMAT = "The official rating ranked: singles or doubles."
_RANKING_AS_OF = (
    "The date the latest replay of the ledger rated as of; null before any "
    "replay. " + _RANKING_NOTE
)
_RANKING_HAS_MORE = (
    "True when more entries follow this page within the ranking's depth."
)


class RankingOut(Schema):
    """One page of a ranking: the established ratings in one rating format,
    best first, optionally in one area. There is no total count.
    """

    rating_format: OfficialRatingFormat = Field(description=_RANKED_FORMAT)
    region: str | None = Field(
        description="The region filter as given, spaces at each end removed, or null."
    )
    city: str | None = Field(
        description="The city filter as given, spaces at each end removed, or null."
    )
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    as_of: date | None = Field(description=_RANKING_AS_OF)
    area_too_small: bool = Field(
        description="True when the area has too few players to list (fewer "
        "than 5 by default): entries is then empty. Always false with no area."
    )
    has_more: bool = Field(description=_RANKING_HAS_MORE)
    entries: list[RankingEntryOut]


class ClubRankingOut(Schema):
    """One page of a Club's ranking: the established ratings of its members
    in one rating format, best first. There is no total count.
    """

    rating_format: OfficialRatingFormat = Field(description=_RANKED_FORMAT)
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    as_of: date | None = Field(description=_RANKING_AS_OF)
    has_more: bool = Field(description=_RANKING_HAS_MORE)
    entries: list[RankingEntryOut]


def _ranking_entries(page: RankingPage) -> list[RankingEntryOut]:
    return [
        RankingEntryOut(
            rank=entry.rank,
            code=entry.state.player.public_code,
            display_name=entry.state.player.display_name,
            rating=shown_rating(entry.state.rating, entry.state.params_version),
            reliability=entry.state.reliability,
            reliability_level=reliability_level(
                entry.state.reliability, established=entry.state.established
            ),
            established=entry.state.established,
            provisional=entry.state.provisional,
            demonstration=DEMONSTRATION_RATINGS,
        )
        for entry in page.entries
    ]


def ranking_out(query: RankingQuery, page: RankingPage) -> RankingOut:
    """``page`` of the ranking ``query`` asked for, as the response."""
    return RankingOut(
        rating_format=query.rating_format,
        region=query.region,
        city=query.city,
        demonstration=DEMONSTRATION_RATINGS,
        as_of=page.as_of,
        area_too_small=page.area_too_small,
        has_more=page.has_more,
        entries=_ranking_entries(page),
    )


def club_ranking_out(query: ClubRankingQuery, page: RankingPage) -> ClubRankingOut:
    """``page`` of the Club's ranking ``query`` asked for, as the response."""
    return ClubRankingOut(
        rating_format=query.rating_format,
        demonstration=DEMONSTRATION_RATINGS,
        as_of=page.as_of,
        has_more=page.has_more,
        entries=_ranking_entries(page),
    )


# Match predictions (#261, ADR 0146).

PREDICTION_NOTE: Final = (
    "An estimate from pilot ratings, not a promise. Ratings change as "
    "matches come in, so the estimate can change too."
)
PREDICTION_SINGLES_NOTE: Final = (
    "The odds have not been checked on singles matches yet: the parameters "
    "were fitted on doubles matches."
)
PREDICTION_UNAVAILABLE_MESSAGE: Final = (
    "Predictions are not available while ratings are being recalculated. "
    "Try again later."
)

_PREDICTION_PLAYER_CODE = Annotated[str, PublicCodePath(CodeType.PLAYER)]


class _OwnMatchQuery(Schema):
    """A match the caller would play in: the parameters a prediction and a
    score simulation share. Each describes ``format`` itself."""

    format: OfficialRatingFormat
    team: list[_PREDICTION_PLAYER_CODE] = Field(
        description="Your team's OPEN Codes, yours included. Repeat it for "
        "your doubles partner. One code for singles, two for doubles."
    )
    opponents: list[_PREDICTION_PLAYER_CODE] = Field(
        description="The other team's OPEN Codes. Repeat it for doubles. "
        "One code for singles, two for doubles."
    )
    scoring_type: Literal["side_out"] = Field(
        "side_out",
        description="Side-out scoring only. Rally scoring has no published "
        "parameters yet.",
    )
    game_target: GameTarget = Field(
        GameTarget.ELEVEN, description="The points a game is played to."
    )
    win_by: WinBy = Field(WinBy.TWO, description="The margin a game is won by.")
    best_of: BestOf = Field(BestOf.ONE, description="How many games a match is.")


class MatchPredictionQuery(_OwnMatchQuery):
    """The match to predict: the two teams, the format, and the game format."""

    format: OfficialRatingFormat = Field(
        description="singles or doubles. Doubles uses each player's overall "
        "doubles rating. Mixed, men's, and women's doubles are category stats "
        "and have no prediction."
    )


class PredictionPlayerOut(Schema):
    """One player in a prediction, with their current rating as it is shown.

    The chance comes from the ratings OPEN calculates with. From parameter set
    v2 on, those can differ from the shown ones below 2.5.
    """

    code: str = Field(description="The player's OPEN Code.")
    side: Literal["team", "opponents"] = Field(
        description="team is your side; opponents is the other."
    )
    rating: RatingOut | None = Field(
        description="The player's current rating in the format, with its "
        "reliability. Null when the player has no rating in it."
    )


class MatchPredictionOut(Schema):
    """The chance that your team wins the match, from the current ratings."""

    format: OfficialRatingFormat
    scoring_type: Literal["side_out"]
    game_target: int
    win_by: int
    best_of: int
    win_percent: int | None = Field(
        description="Your team's chance to win the match, as a whole percent "
        "from 1 to 99. Null when a player has no rating in the format."
    )
    players: list[PredictionPlayerOut] = Field(
        description="Your team, then the opponents, in the order you sent them."
    )
    unrated: list[str] = Field(
        description="The OPEN Codes of the players with no rating in the format."
    )
    provisional: bool = Field(description="True when any rating used is provisional.")
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    note: str = Field(description="Plain words to show with the estimate.")


# Score simulations (#736, ADR 0160).

SIMULATION_NOTE: Final = (
    "An estimate from pilot ratings, not a promise. The real change "
    "can differ: any match rated first changes the starting point, and a "
    "later recalculation can too."
)
SIMULATION_SELF_REPORTED_NOTE: Final = "It assumes that both teams confirm the match."
SIMULATION_SINGLES_NOTE: Final = (
    "The change has not been checked on singles matches yet: the parameters "
    "were fitted on doubles matches."
)
SIMULATION_LOWERING_WIN: Final = (
    "Your rating follows the share of points you win. You were expected to "
    "win a larger share, so this win would lower it."
)
SIMULATION_LOWERING_WIN_LITTLE: Final = (
    "Your rating follows the share of points you win. You were expected to "
    "win a larger share, so this win would lower it by less than 0.01."
)
SIMULATION_REPEAT_LIMIT: Final = (
    "This match would not count, so it would not change your rating. The "
    "same two teams have already reported as many matches themselves as OPEN "
    "counts in 90 days."
)
SIMULATION_NOT_COUNTED: Final = (
    "This match would not count, so it would not change your rating."
)
SIMULATION_UNAVAILABLE_MESSAGE: Final = (
    "A score can't be tried right now. Try again in a moment."
)

# The document shows the pattern, but ``validate_match`` refuses a game that
# breaks it, so its 422 is a match submission's and names the game.
_GAME_PATTERN: Final = r"[0-9]{1,3}-[0-9]{1,3}"
_SIMULATED_GAMES = Annotated[
    list[Annotated[str, Field(json_schema_extra={"pattern": f"^{_GAME_PATTERN}$"})]],
    BeforeValidator(
        _at_most(MAX_GAME_ENTRIES, f"Enter at most {MAX_GAME_ENTRIES} games.")
    ),
    Field(json_schema_extra={"maxItems": MAX_GAME_ENTRIES}),
]


class RatingSimulationQuery(_OwnMatchQuery):
    """The finished match to try: the teams, the kind of match, and the score."""

    format: OfficialRatingFormat = Field(
        description="singles or doubles. Doubles means your overall doubles "
        "rating. A mixed, men's, or women's doubles match changes that rating "
        "by the same amount, so no category is asked for."
    )
    match_type: MatchType = Field(
        description="The kind of match. A tournament counts most, then a "
        "league, then verified rec play (rec_verified), then a match the "
        "players report themselves (self_reported), which is taken as "
        "confirmed by both teams."
    )
    games: _SIMULATED_GAMES = Field(
        description="The score of each game in order, your team's points "
        "first, such as 11-7. Repeat it for each game. The games must finish "
        "the match."
    )

    def scores(self) -> list[tuple[int, ...]]:
        """Each game's points, the caller's team first. Empty for a game that
        is not two scores, which ``validate_match`` refuses by its place."""
        return [
            tuple(int(points) for points in game.split("-"))
            if re.fullmatch(_GAME_PATTERN, game)
            else ()
            for game in self.games
        ]


class SimulatedGameOut(Schema):
    """One game's points."""

    team: int = Field(description="Your team's points.")
    opponents: int = Field(description="The other team's points.")


class RatingSimulationOut(Schema):
    """What a finished score would do to your own rating. It names no other
    player's change."""

    format: OfficialRatingFormat
    match_type: MatchType
    scoring_type: Literal["side_out"]
    game_target: int
    win_by: int
    best_of: int
    games: list[SimulatedGameOut] = Field(
        description="The score you sent, in the order you sent it."
    )
    outcome: Literal["estimated", "unrated", "repeat_limit", "not_counted"] = Field(
        description="estimated: change holds the estimate. unrated: a player "
        "has no rating in the format. repeat_limit: the same two teams have "
        "already reported as many matches themselves as OPEN counts in 90 "
        "days, so this one would not count. not_counted: the match would not "
        "count for another reason."
    )
    change: float | None = Field(
        description="The change to your rating in the format, up or down. "
        f"{SHOWN_CHANGE} Null unless outcome is estimated."
    )
    explanation: str | None = Field(
        description="Plain words to show with the outcome: why a win would "
        "lower your rating, or why the match would not count. Null when there "
        "is nothing to explain."
    )
    unrated: list[str] = Field(
        description="The OPEN Codes of the players with no rating in the format."
    )
    provisional: bool = Field(description="True when any rating used is provisional.")
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    note: str = Field(description="Plain words to show with the estimate.")
