"""The one way out for community stats (issue #721, ADR 0153).

Community stats are charts about OPEN as a whole. This module turns raw
counts into published charts, and no other code may (CS22). ADR 0153 numbers
the rules, and each constant and function here names the rules it applies.
A way around this module is a security bug (hard rule 8).

It reads no row, clock, or setting, and it logs nothing. The caller passes
the players of ``apps.ratings.percentiles.percentile_population()`` (CS1)
with each player's own settings (CS2), or counts of
``Match.objects.counted()`` (CS4). An error has a fixed text, never a value
that was passed in, and no input shows its values in a ``repr``.

Never store, log, or return an input, or put one in a task's arguments. Keep
only the ``Disclosure`` a function returns, with ``METHODS_VERSION``.
"""

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Final, Literal

from apps.matches.models import MatchFormat, OfficialRatingFormat
from apps.players.models import GenderDivision
from apps.ratings.schemas import DEMONSTRATION_RATINGS

# CS22: a release stores the version of the methods that made it. Change it
# with any change to what this module publishes.
METHODS_VERSION: Final = "2"

# CS13: a count is rounded down to a multiple of this.
ROUNDING: Final = 10
# CS10: the fewest players or matches behind a count.
MINIMUM_COUNT: Final = 10
# CS10: the fewest matches in a group of predicted matches.
MINIMUM_PREDICTED: Final = 20
# CS12: a group that needs 20 players appears at 25, and stays until it has
# fewer than 20.
APPEARS_AT: Final = 25
STAYS_AT: Final = 20
# CS16: the fewest groups in a player chart, the division chart apart.
MINIMUM_GROUPS: Final = 3
# CS3: the youngest player a detail chart counts.
MINIMUM_AGE: Final = 18
# CS11: the fewest players in a rating spread, and matches in a whole chart.
MINIMUM_SPREAD: Final = 50
MINIMUM_BY_MONTH: Final = 10
MINIMUM_BY_WEEKDAY: Final = 100
MINIMUM_BY_FORMAT: Final = 100
MINIMUM_BY_HOUR: Final = 200
MINIMUM_PREDICTIONS: Final = 200
# CS19: a percentage about people stops at 10 and 90 in a group of up to this
# many, and at 5 and 95 in a larger one.
SMALL_PEOPLE_GROUP: Final = 40

# CS24: fixed lists of names, each in the order a chart shows them.
WEEKDAYS: Final = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
MATCH_FORMATS: Final[tuple[str, ...]] = tuple(MatchFormat.values)
HOURS: Final = tuple(str(hour) for hour in range(24))
# The win chances, in whole percents, a group of predicted matches covers.
CHANCE_GROUPS: Final = tuple((low, low + 10) for low in range(0, 100, 10))
# The upset rate groups by the chance of the team with the lower chance.
UPSET_CHANCE_GROUPS: Final = CHANCE_GROUPS[:5]
DIVISIONS: Final[tuple[str, ...]] = tuple(GenderDivision.values)
# CS8: the 50 states and the District of Columbia, by full name. Alphabetical,
# which is also the order that settles a tie in CS15.
US_STATES: Final = (
    "Alabama",
    "Alaska",
    "Arizona",
    "Arkansas",
    "California",
    "Colorado",
    "Connecticut",
    "Delaware",
    "District of Columbia",
    "Florida",
    "Georgia",
    "Hawaii",
    "Idaho",
    "Illinois",
    "Indiana",
    "Iowa",
    "Kansas",
    "Kentucky",
    "Louisiana",
    "Maine",
    "Maryland",
    "Massachusetts",
    "Michigan",
    "Minnesota",
    "Mississippi",
    "Missouri",
    "Montana",
    "Nebraska",
    "Nevada",
    "New Hampshire",
    "New Jersey",
    "New Mexico",
    "New York",
    "North Carolina",
    "North Dakota",
    "Ohio",
    "Oklahoma",
    "Oregon",
    "Pennsylvania",
    "Rhode Island",
    "South Carolina",
    "South Dakota",
    "Tennessee",
    "Texas",
    "Utah",
    "Vermont",
    "Virginia",
    "Washington",
    "West Virginia",
    "Wisconsin",
    "Wyoming",
)
# CS7: the first and last age of each band. The last band has no last age.
AGE_BANDS: Final = ((18, 29), (30, 39), (40, 49), (50, 59), (60, 69), (70, None))
# CS9: the bands of the rating spread. The last one also holds 8.0.
LOWEST_RATING: Final = 2.0
HIGHEST_RATING: Final = 8.0
BAND_WIDTH: Final = 0.5
RATING_BANDS: Final = 12

# CS8: shown with every published division chart, whether or not anyone hides
# their division, so it tells nobody that someone does.
DIVISION_NOTE: Final = "Players who hide their gender division are left out."

# The texts of every error. None holds a value.
BAD_COUNT: Final = "A count must be a whole number that is possible."
DUPLICATE_GROUP: Final = "A group is given twice."
MIXED_VERSIONS: Final = "Two engine or parameter versions are never mixed."
NO_GROUPS: Final = "Give at least one group: the version comes from it."
BAD_FLAG: Final = "A setting must be True or False."
BAD_FORMAT: Final = "A player chart covers singles or doubles only."
BAD_MEAN: Final = "A mean chance must be from 0 to 1, and only for matches."
BAD_MONTHS: Final = "Give the first day of the first month and of the last."
BAD_PREVIOUS: Final = "Give a list of the names of the last release."
BAD_RATING: Final = "A rating must be from 2.0 to 8.0."
BAD_ROUNDED_COUNT: Final = "A rounded count holds one rounded number."
UNKNOWN_GROUP: Final = "A group is not in the chart's fixed list."


class CommunityChart(StrEnum):
    """Every community chart these rules publish."""

    RATING_SPREAD = "rating_spread"
    RATINGS_BY_AGE = "ratings_by_age"
    RATINGS_BY_DIVISION = "ratings_by_division"
    PLAYERS_BY_STATE = "players_by_state"
    MATCHES_BY_MONTH = "matches_by_month"
    MATCHES_BY_WEEKDAY = "matches_by_weekday"
    MATCHES_BY_FORMAT = "matches_by_format"
    MATCHES_BY_HOUR = "matches_by_hour"
    UPSET_RATE = "upset_rate"
    LIVE_PREDICTIONS = "live_predictions"


class SizeRange(StrEnum):
    """About how many players a group has, instead of a count."""

    # CS13. The text above is in the API document.

    FROM_20 = "20 to 49"
    FROM_50 = "50 to 99"
    FROM_100 = "100 to 249"
    FROM_250 = "250 to 499"
    FROM_500 = "500 to 999"
    FROM_1000 = "1,000 or more"


# What a chart publishes. These types hold published values only.


@dataclass(frozen=True, slots=True, kw_only=True)
class RoundedCount:
    """A count rounded down to the nearest 10, or only "fewer than" (CS13)."""

    at_least: int | None
    fewer_than: int | None

    def __post_init__(self) -> None:
        if self.at_least is None:
            valid = self.fewer_than in (MINIMUM_COUNT, MINIMUM_PREDICTED)
        else:
            valid = (
                self.fewer_than is None
                and self.at_least >= MINIMUM_COUNT
                and self.at_least % ROUNDING == 0
            )
        if not valid:
            raise ValueError(BAD_ROUNDED_COUNT)


@dataclass(frozen=True, slots=True)
class CountGroup:
    """A group and its rounded count."""

    name: str
    count: RoundedCount


@dataclass(frozen=True, slots=True)
class BandGroup:
    """A rating band, one or more merged, and its rounded count (CS9, CS14).

    ``rating_from`` and ``rating_to`` are the ends in the name, as numbers.
    They are the edges of fixed bands, never a player's rating.
    """

    name: str
    rating_from: float
    rating_to: float
    count: RoundedCount


@dataclass(frozen=True, slots=True)
class SizeGroup:
    """A state and how many players it has, never their ratings (CS8)."""

    name: str
    size: SizeRange


@dataclass(frozen=True, slots=True)
class RatingGroup:
    """A group of a detail chart: its median and the middle half (CS13)."""

    name: str
    size: SizeRange
    median: float
    middle_low: float
    middle_high: float


@dataclass(frozen=True, slots=True)
class PredictionGroup:
    """Matches with a similar predicted chance, and the percentage of them
    that were upsets or wins.

    ``mean_chance`` is the mean chance the engine gave them, as a whole
    percent. Both are None in a group that is too small (CS20)."""

    name: str
    matches: RoundedCount
    percentage: int | None
    mean_chance: int | None


type Group = CountGroup | BandGroup | SizeGroup | RatingGroup | PredictionGroup


@dataclass(frozen=True, slots=True, kw_only=True)
class EngineVersion:
    """The engine and the parameters that made a chart's ratings or
    predictions (CS22)."""

    engine_version: str
    parameters_version: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Progress:
    """How far a withheld chart is to its minimum (CS17)."""

    so_far: RoundedCount
    minimum: int


@dataclass(frozen=True, slots=True, kw_only=True)
class PublishedChart:
    """A chart that shows. It never says that a group is missing (CS18)."""

    chart: CommunityChart
    rating_format: str | None
    demonstration: bool
    groups: tuple[Group, ...]
    note: str | None = None
    version: EngineVersion | None = None
    status: Literal["published"] = field(default="published", init=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class PublishedPredictions(PublishedChart):
    """A chart of predicted matches that shows.

    ``matches`` is the least that the whole chart can cover, worked out from
    what it shows: the chart's minimum, or the rounded counts of its groups
    added up when that is more. So it is never more than the true number, and
    it tells nothing of a group that is too small (CS18, CS20). Never put the
    true total here, rounded or not.
    """

    matches: RoundedCount


@dataclass(frozen=True, slots=True, kw_only=True)
class WithheldChart:
    """A chart that says only that it is sparse (CS17).

    ``progress`` is None once the minimum is met, and always for a detail
    chart.
    """

    chart: CommunityChart
    rating_format: str | None
    demonstration: bool
    progress: Progress | None
    version: EngineVersion | None = None
    status: Literal["sparse"] = field(default="sparse", init=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class Disclosure:
    """The outcome of the rules for one chart: all that a release may keep.

    ``chart`` is what a viewer gets. ``large_enough`` is for the next release
    of the same chart and format, as its ``previous`` (CS12): the groups that
    were large enough, with one that CS15 hid and those of a withheld chart.
    Store it with the release (CS22) and never return it to anyone, since it
    names a hidden group. It is empty for a chart whose groups have no gap
    between appearing and disappearing.
    """

    chart: PublishedChart | WithheldChart
    large_enough: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class PeoplePercentage:
    """A percentage about people: ``percent`` itself, or only that it is under
    or over it (CS19)."""

    percent: int
    bound: Literal["exact", "under", "over"]


# What a caller passes for each player of the population (CS1). These are
# personal data: no value shows in a repr, and no setting has a default, so a
# caller cannot forget one.


def _check_flags(*flags: object) -> None:
    """Refuse a privacy level given as a flag: "private" is truthy."""
    if not all(isinstance(flag, bool) for flag in flags):
        raise ValueError(BAD_FLAG)


@dataclass(frozen=True, slots=True, kw_only=True)
class AgePlayer:
    """``shows_age``: ``age_group_visibility`` is on (CS2)."""

    birth_year: int = field(repr=False)
    rating: float = field(repr=False)
    shows_age: bool = field(repr=False)

    def __post_init__(self) -> None:
        _check_flags(self.shows_age)


@dataclass(frozen=True, slots=True, kw_only=True)
class DivisionPlayer:
    """``shows_division``: ``gender_division_visibility`` is on (CS2).
    ``adult_on_release_day``: 18 by the end-of-month rule (CS3)."""

    division: str = field(repr=False)
    rating: float = field(repr=False)
    shows_division: bool = field(repr=False)
    adult_on_release_day: bool = field(repr=False)

    def __post_init__(self) -> None:
        _check_flags(self.shows_division, self.adult_on_release_day)


@dataclass(frozen=True, slots=True, kw_only=True)
class StatePlayer:
    """``shows_region``: ``city_region_visibility`` is on, and
    ``shows_in_area_rankings``: ``area_ranking_visibility`` is (CS2).
    ``state`` is a name in ``US_STATES``, or None when the region is none."""

    state: str | None = field(repr=False)
    shows_region: bool = field(repr=False)
    shows_in_area_rankings: bool = field(repr=False)
    adult_on_release_day: bool = field(repr=False)

    def __post_init__(self) -> None:
        _check_flags(
            self.shows_region, self.shows_in_area_rankings, self.adult_on_release_day
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class PredictedMatches:
    """The counted matches with a predicted chance from ``chance_from`` to
    ``chance_to``, one of ``CHANCE_GROUPS``. ``hits`` of them were upsets, or
    wins for the team with that chance.

    Count each match once, for one team, never once per team: a match counted
    for both would pass the minimums with half the matches (CS10, CS11).
    Choose that team without looking at the result. Always taking the winner
    would show 100 percent in every group.

    ``mean_chance`` is the engine's mean chance of those teams, from 0 to 1,
    and None with no match. ``version`` made every chance, and is None only
    when no replay ever ran."""

    chance_from: int = field(repr=False)
    chance_to: int = field(repr=False)
    matches: int = field(repr=False)
    hits: int = field(repr=False)
    mean_chance: float | None = field(repr=False)
    version: EngineVersion | None = field(repr=False)


def _checked(count: int) -> int:
    # A bool is an int to isinstance().
    if type(count) is not int or count < 0:
        raise ValueError(BAD_COUNT)
    return count


def _rounded(count: int, minimum: int = MINIMUM_COUNT) -> RoundedCount:
    """CS13, and CS20's "fewer than" under ``minimum``."""
    if count < minimum:
        return RoundedCount(at_least=None, fewer_than=minimum)
    return RoundedCount(at_least=count // ROUNDING * ROUNDING, fewer_than=None)


def _progress(count: int, minimum: int) -> Progress | None:
    """CS17: rounded progress, and none once the minimum is met."""
    if count >= minimum:
        return None
    return Progress(so_far=_rounded(count), minimum=minimum)


# Match charts. They count matches and name nobody, so no group is hidden and
# a small one shows as "fewer than 10" (CS20).


def _match_counts(
    chart: CommunityChart, counts: Sequence[tuple[str, int]], *, minimum: int
) -> Disclosure:
    """CS10, CS11, CS13, CS17, and CS20 for a chart of match counts."""
    progress = _progress(sum(_checked(count) for _, count in counts), minimum)
    if progress is not None:
        return Disclosure(
            chart=WithheldChart(
                chart=chart, rating_format=None, demonstration=False, progress=progress
            )
        )
    return Disclosure(
        chart=PublishedChart(
            chart=chart,
            rating_format=None,
            demonstration=False,
            groups=tuple(CountGroup(name, _rounded(count)) for name, count in counts),
        )
    )


def matches_by_month(
    counts: Mapping[date, int], *, first: date, last: date
) -> Disclosure:
    """The matches played in each month from ``first`` to ``last``.

    ``counts`` is keyed by the first day of the month. ``first`` and ``last``
    are the caller's own fixed dates, before December 9999. Never take them
    from the matches: a chart that starts at the first match would tell an
    empty month from one with 9 (CS20).
    """
    # A datetime is a date to isinstance(), and does not compare with one.
    if type(first) is not date or type(last) is not date:
        raise ValueError(BAD_MONTHS)
    # The month after the last one must exist.
    if first.day != 1 or last.day != 1 or not first <= last < date(9999, 12, 1):
        raise ValueError(BAD_MONTHS)
    months = []
    month = first
    while month <= last:
        months.append(month)
        month = date(month.year + month.month // 12, month.month % 12 + 1, 1)
    # A datetime equals no date, so it is refused as well.
    if not set(counts) <= set(months):
        raise ValueError(UNKNOWN_GROUP)
    return _match_counts(
        CommunityChart.MATCHES_BY_MONTH,
        [(f"{month:%Y-%m}", counts.get(month, 0)) for month in months],
        minimum=MINIMUM_BY_MONTH,
    )


def matches_by_weekday(counts: Mapping[int, int]) -> Disclosure:
    """The matches played on each weekday, 0 for Monday (``date.weekday()``)."""
    if not set(counts) <= set(range(len(WEEKDAYS))):
        raise ValueError(UNKNOWN_GROUP)
    return _match_counts(
        CommunityChart.MATCHES_BY_WEEKDAY,
        [(name, counts.get(day, 0)) for day, name in enumerate(WEEKDAYS)],
        minimum=MINIMUM_BY_WEEKDAY,
    )


def matches_by_format(counts: Mapping[str, int]) -> Disclosure:
    """The matches of each ``Match.format``. A category, which names a
    division, is refused (CS4)."""
    if not set(counts) <= set(MATCH_FORMATS):
        raise ValueError(UNKNOWN_GROUP)
    return _match_counts(
        CommunityChart.MATCHES_BY_FORMAT,
        [(name, counts.get(name, 0)) for name in MATCH_FORMATS],
        minimum=MINIMUM_BY_FORMAT,
    )


def matches_by_hour(counts: Mapping[int, int]) -> Disclosure:
    """The matches that started in each hour of the day, 0 to 23."""
    if not set(counts) <= set(range(len(HOURS))):
        raise ValueError(UNKNOWN_GROUP)
    return _match_counts(
        CommunityChart.MATCHES_BY_HOUR,
        [(name, counts.get(hour, 0)) for hour, name in enumerate(HOURS)],
        minimum=MINIMUM_BY_HOUR,
    )


def _whole_percent(part: int, whole: int) -> int:
    """CS13: a whole percentage, with a half rounded up, in integer math."""
    return (200 * part + whole) // (2 * whole)


def _checked_mean(mean: float | None, matches: int) -> float | None:
    """The mean chance of a group, which only a group with a match has.

    It can be just past the end of its group: the engine's mean is a float.
    """
    # A NaN is in no range.
    valid = type(mean) is float and 0 <= mean <= 1 if matches else mean is None
    if not valid:
        raise ValueError(BAD_MEAN)
    return mean


def _mean_percent(mean: float) -> int:
    """CS13: a chance as a whole percent with a half rounded up, of the number
    as it is written, like ``_statistic``."""
    written = Decimal(repr(mean)) * 100
    return int(written.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _prediction_group(
    name: str, matches: int, hits: int, mean: float | None
) -> PredictionGroup:
    """CS10, CS13, and CS20 for one group."""
    count = _rounded(matches, MINIMUM_PREDICTED)
    if matches < MINIMUM_PREDICTED or mean is None:
        return PredictionGroup(name, count, percentage=None, mean_chance=None)
    return PredictionGroup(
        name,
        count,
        percentage=_whole_percent(hits, matches),
        mean_chance=_mean_percent(mean),
    )


def _predictions(
    chart: CommunityChart,
    groups: Sequence[PredictedMatches],
    *,
    chances: Sequence[tuple[int, int]],
) -> Disclosure:
    """CS10, CS11, CS13, CS17, and CS20 for a chart of predicted matches.

    Every group of ``chances`` shows, one that was not passed with 0 matches.
    """
    if not groups:
        raise ValueError(NO_GROUPS)
    version = groups[0].version
    if any(group.version != version for group in groups):
        raise ValueError(MIXED_VERSIONS)
    by_chance: dict[tuple[int, int], tuple[int, int, float | None]] = {}
    for group in groups:
        chance = (group.chance_from, group.chance_to)
        # 50.0 and False equal a whole number in the list, so check the type.
        if any(type(end) is not int for end in chance) or chance not in chances:
            raise ValueError(UNKNOWN_GROUP)
        if chance in by_chance:
            raise ValueError(DUPLICATE_GROUP)
        if _checked(group.hits) > _checked(group.matches):
            raise ValueError(BAD_COUNT)
        mean = _checked_mean(group.mean_chance, group.matches)
        by_chance[chance] = (group.matches, group.hits, mean)
    counts = [
        (f"{low} to {high}", *by_chance.get((low, high), (0, 0, None)))
        for low, high in chances
    ]
    progress = _progress(
        sum(matches for _, matches, _, _ in counts), MINIMUM_PREDICTIONS
    )
    if progress is not None:
        return Disclosure(
            chart=WithheldChart(
                chart=chart,
                rating_format=None,
                demonstration=DEMONSTRATION_RATINGS,
                progress=progress,
                version=version,
            )
        )
    shown = tuple(_prediction_group(*count) for count in counts)
    # From the published counts alone: see PublishedPredictions.
    in_groups = sum(group.matches.at_least or 0 for group in shown)
    return Disclosure(
        chart=PublishedPredictions(
            chart=chart,
            rating_format=None,
            demonstration=DEMONSTRATION_RATINGS,
            groups=shown,
            version=version,
            matches=_rounded(max(MINIMUM_PREDICTIONS, in_groups)),
        )
    )


def upset_rate(groups: Sequence[PredictedMatches]) -> Disclosure:
    """How often the team with the lower chance won, by that team's chance.

    The groups are ``UPSET_CHANCE_GROUPS``, so one above 50 is refused. A
    shared end belongs to the group above it: a chance of 40 is in 40 to 50.
    An even match, with a chance of exactly 50, has no team with the lower
    chance, so leave it out. Each match counts once. A group that is not
    passed shows like an empty one (CS20), but pass at least one, since the
    version comes from it. All must be of one engine and parameter version
    (CS11). The percentages are about matches, so CS19 does not cap them.
    """
    return _predictions(CommunityChart.UPSET_RATE, groups, chances=UPSET_CHANCE_GROUPS)


def live_predictions(groups: Sequence[PredictedMatches]) -> Disclosure:
    """How often a team with each predicted chance won, in ``CHANCE_GROUPS``.

    Each match counts once, for one team, never once per team. Otherwise as
    for ``upset_rate``.
    """
    return _predictions(CommunityChart.LIVE_PREDICTIONS, groups, chances=CHANCE_GROUPS)


# Player charts


@dataclass(frozen=True, slots=True)
class _Group:
    """A group before the size rules. ``ratings`` stays empty for a state,
    and ``first`` and ``last`` are the group's first and last band."""

    name: str
    size: int = field(repr=False)
    ratings: tuple[float, ...] = field(default=(), repr=False)
    first: int = 0
    last: int = 0


type _Limit = Callable[[str], int]


def _official(rating_format: str) -> str:
    """CS6: singles or doubles, never a category, which names a division."""
    if rating_format not in OfficialRatingFormat.values:
        raise ValueError(BAD_FORMAT)
    return str(rating_format)


def _detail_limit(previous: Collection[str]) -> _Limit:
    """CS12: 20 for a group the last release had by exactly this name, or 25."""
    # A str is a collection too, of characters.
    if isinstance(previous, str):
        raise ValueError(BAD_PREVIOUS)
    kept = frozenset(previous)
    return lambda name: STAYS_AT if name in kept else APPEARS_AT


def _checked_rating(rating: float) -> float:
    # False for a NaN as well.
    if not LOWEST_RATING <= rating <= HIGHEST_RATING:
        raise ValueError(BAD_RATING)
    return rating


def _merge(
    bands: Sequence[Sequence[float]], *, name: Callable[[int, int], str], limit: _Limit
) -> list[_Group]:
    """CS14: join each band that is too small to the next one up.

    ``name`` gives the name of a group from its first and last band, and
    ``limit`` the fewest players a group with exactly that name needs. What
    is left at the top joins the group below, and is tested again with its
    new ends. Only a lone group can still be too small.
    """
    groups: list[_Group] = []
    first = 0
    ratings: tuple[float, ...] = ()
    for last, band in enumerate(bands):
        ratings += tuple(band)
        if len(ratings) >= limit(name(first, last)):
            groups.append(_Group(name(first, last), len(ratings), ratings, first, last))
            first = last + 1
            ratings = ()
    last = len(bands) - 1
    if first > last:
        return groups
    while groups:
        below = groups.pop()
        first = below.first
        ratings = below.ratings + ratings
        if len(ratings) >= limit(name(first, last)):
            break
    return [*groups, _Group(name(first, last), len(ratings), ratings, first, last)]


def _large_enough(groups: Sequence[_Group], limit: _Limit) -> list[_Group]:
    return [group for group in groups if group.size >= limit(group.name)]


def _shown(groups: Sequence[_Group], large: Sequence[_Group]) -> list[_Group]:
    """CS15 and CS16: the groups to show, or none when the chart is withheld.

    When a group is too small, the smallest of the others is hidden too, the
    first in the chart's order on a tie.
    """
    shown = list(large)
    if shown and len(large) < len(groups):
        # min() keeps the first of equals.
        shown.remove(min(shown, key=lambda group: group.size))
    return shown if len(shown) >= MINIMUM_GROUPS else []


def _size_range(size: int) -> SizeRange:
    """CS13. Only for a group that is large enough."""
    if size < 50:
        return SizeRange.FROM_20
    if size < 100:
        return SizeRange.FROM_50
    if size < 250:
        return SizeRange.FROM_100
    if size < 500:
        return SizeRange.FROM_250
    if size < 1000:
        return SizeRange.FROM_500
    return SizeRange.FROM_1000


def _statistic(ordered: Sequence[float], percent: int) -> float:
    """CS13: the given rating at ``percent``, never an average of two,
    rounded to 0.1 with a half up.

    The position is rounded up to a whole one in integer math. The rounding
    is of the number as it is written, since a binary float has no exact half.
    """
    position = -(-len(ordered) * percent // 100)
    written = Decimal(repr(ordered[position - 1]))
    return float(written.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _rating_group(group: _Group) -> RatingGroup:
    ordered = sorted(group.ratings)
    return RatingGroup(
        name=group.name,
        size=_size_range(group.size),
        median=_statistic(ordered, 50),
        middle_low=_statistic(ordered, 25),
        middle_high=_statistic(ordered, 75),
    )


def _player_chart(
    chart: CommunityChart,
    *,
    rating_format: str,
    demonstration: bool,
    groups: Iterable[Group],
    large_enough: Iterable[_Group] = (),
    progress: Progress | None = None,
    note: str | None = None,
    version: EngineVersion | None = None,
) -> Disclosure:
    """The chart of ``groups``, or a withheld one when there are none."""
    shown = tuple(groups)
    names = tuple(group.name for group in large_enough)
    if not shown:
        return Disclosure(
            chart=WithheldChart(
                chart=chart,
                rating_format=rating_format,
                demonstration=demonstration,
                progress=progress,
                version=version,
            ),
            large_enough=names,
        )
    return Disclosure(
        chart=PublishedChart(
            chart=chart,
            rating_format=rating_format,
            demonstration=demonstration,
            groups=shown,
            note=note,
            version=version,
        ),
        large_enough=names,
    )


def _rating_band_ends(first: int, last: int) -> tuple[float, float]:
    return (
        LOWEST_RATING + BAND_WIDTH * first,
        LOWEST_RATING + BAND_WIDTH * (last + 1),
    )


def _rating_band_name(first: int, last: int) -> str:
    low, high = _rating_band_ends(first, last)
    return f"{low:.1f} to {high:.1f}"


def _band_group(group: _Group) -> BandGroup:
    low, high = _rating_band_ends(group.first, group.last)
    return BandGroup(
        name=group.name,
        rating_from=low,
        rating_to=high,
        count=_rounded(group.size),
    )


def rating_spread(
    ratings: Iterable[float], *, rating_format: str, version: EngineVersion | None
) -> Disclosure:
    """How the ratings of one format are spread, in bands.

    Pass the shown ratings (ADR 0170) of
    ``percentile_population(rating_format)``, and nothing else (CS1). ``version`` is the one version that made them all
    (CS22). Pass it for a format with no rating too, so that a missing
    version never tells zero players from 9 (CS17). It is None only when no
    rating was ever calculated.
    """
    rating_format = _official(rating_format)
    bands: list[list[float]] = [[] for _ in range(RATING_BANDS)]
    for rating in ratings:
        band = int((_checked_rating(rating) - LOWEST_RATING) // BAND_WIDTH)
        bands[min(band, RATING_BANDS - 1)].append(rating)
    progress = _progress(sum(map(len, bands)), MINIMUM_SPREAD)

    def limit(_name: str) -> int:
        return MINIMUM_COUNT

    groups = _merge(bands, name=_rating_band_name, limit=limit)
    shown = _shown(groups, _large_enough(groups, limit)) if progress is None else []
    return _player_chart(
        CommunityChart.RATING_SPREAD,
        rating_format=rating_format,
        demonstration=DEMONSTRATION_RATINGS,
        groups=map(_band_group, shown),
        progress=progress,
        version=version,
    )


def _age_band_name(first: int, last: int) -> str:
    low, high = AGE_BANDS[first][0], AGE_BANDS[last][1]
    return f"{low} and over" if high is None else f"{low} to {high}"


def ratings_by_age(
    players: Iterable[AgePlayer],
    *,
    rating_format: str,
    release_year: int,
    previous: Collection[str],
    version: EngineVersion | None,
) -> Disclosure:
    """The ratings of each age band, by the age on January 1 (CS7).

    ``previous`` is ``large_enough`` of the last release of this chart and
    format, and empty when there is none or it was withdrawn (CS12, CS21).
    ``version`` is as for ``rating_spread`` (CS22).
    """
    rating_format = _official(rating_format)
    bands: list[list[float]] = [[] for _ in AGE_BANDS]
    for player in players:
        # The end-of-month rule: nobody has had this year's birthday yet.
        age = release_year - player.birth_year - 1
        if not player.shows_age or age < MINIMUM_AGE:
            continue
        band = sum(age >= first for first, _ in AGE_BANDS) - 1
        bands[band].append(_checked_rating(player.rating))
    limit = _detail_limit(previous)
    groups = _merge(bands, name=_age_band_name, limit=limit)
    large = _large_enough(groups, limit)
    return _player_chart(
        CommunityChart.RATINGS_BY_AGE,
        rating_format=rating_format,
        demonstration=DEMONSTRATION_RATINGS,
        groups=map(_rating_group, _shown(groups, large)),
        large_enough=large,
        version=version,
    )


def ratings_by_division(
    players: Iterable[DivisionPlayer],
    *,
    rating_format: str,
    previous: Collection[str],
    version: EngineVersion | None,
) -> Disclosure:
    """The ratings of the men's and the women's division: both or neither
    (CS16). A player with another division, or none, is left out.

    ``previous`` and ``version`` are as for ``ratings_by_age``.
    """
    rating_format = _official(rating_format)
    ratings: dict[str, list[float]] = {division: [] for division in DIVISIONS}
    for player in players:
        if not player.shows_division or not player.adult_on_release_day:
            continue
        if player.division in ratings:
            ratings[player.division].append(_checked_rating(player.rating))
    groups = [
        _Group(division, len(ratings[division]), tuple(ratings[division]))
        for division in DIVISIONS
    ]
    large = _large_enough(groups, _detail_limit(previous))
    return _player_chart(
        CommunityChart.RATINGS_BY_DIVISION,
        rating_format=rating_format,
        demonstration=DEMONSTRATION_RATINGS,
        groups=map(_rating_group, large if len(large) == len(groups) else []),
        large_enough=large,
        note=DIVISION_NOTE,
        version=version,
    )


def players_by_state(
    players: Iterable[StatePlayer], *, rating_format: str, previous: Collection[str]
) -> Disclosure:
    """How many players each US state has, never their ratings (CS8).

    A state that is None or not in ``US_STATES`` is left out, and never
    logged. ``previous`` is as for ``ratings_by_age``.
    """
    rating_format = _official(rating_format)
    counts = dict.fromkeys(US_STATES, 0)
    for player in players:
        if (
            player.shows_region
            and player.shows_in_area_rankings
            and player.adult_on_release_day
            and player.state in counts
        ):
            counts[player.state] += 1
    groups = [_Group(state, count) for state, count in counts.items()]
    large = _large_enough(groups, _detail_limit(previous))
    return _player_chart(
        CommunityChart.PLAYERS_BY_STATE,
        rating_format=rating_format,
        # CS25: it shows no rating.
        demonstration=False,
        groups=[
            SizeGroup(group.name, _size_range(group.size))
            for group in _shown(groups, large)
        ],
        large_enough=large,
    )


def people_percentage(
    part: int, group_size: int, *, was_large_enough: bool
) -> PeoplePercentage | None:
    """The share of a group of players, or None when the group is too small.

    No chart planned today shows a percentage about people. One that does
    must use this, so that it is never extreme (CS19). ``was_large_enough``
    says whether the last release of the chart had this group (CS12).
    """
    _check_flags(was_large_enough)
    if _checked(part) > _checked(group_size):
        raise ValueError(BAD_COUNT)
    if group_size < (STAYS_AT if was_large_enough else APPEARS_AT):
        return None
    percent = _whole_percent(part, group_size)
    lowest = 10 if group_size <= SMALL_PEOPLE_GROUP else 5
    if percent < lowest:
        return PeoplePercentage(percent=lowest, bound="under")
    if percent > 100 - lowest:
        return PeoplePercentage(percent=100 - lowest, bound="over")
    return PeoplePercentage(percent=percent, bound="exact")
