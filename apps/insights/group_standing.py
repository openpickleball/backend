"""Where a player stands in their age group and division (#738, ADR 0168).

A standing is one of three words, such as "top 25%", for the player's own
rating next to two numbers of the last monthly release: the median and the
top of the middle half of the player's own group, in the ratings by age and
in the ratings by division.

It is safe because it counts nobody. It reads the stored release, which every
signed-in player can read, and the player's own rows. So the answer tells
nothing about another player that the chart does not. Never read another
player's row here, count the group again, or say how close a group is to the
minimum. Never load ``CommunityRelease.large_enough``, which names hidden
groups (CS22). A way around this is a security bug (hard rule 8).

``percentile_population()`` decides whether the player counts now. The
player's own settings are read only to give the reason when they do not.

Nothing here is rating math (hard rule 2): the rating is only compared, and
never rounded. It is the shown one (``apps.ratings.shown``, ADR 0170), because
the chart holds shown ratings too. Nothing is stored, cached, or logged.
"""

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.insights.disclosure import CommunityChart, SizeRange
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.players.age import ADULT_AGE, age_on, is_adult
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.ratings.models import RatingState
from apps.ratings.percentiles import percentile_population
from apps.ratings.shown import shown_rating

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.matches.models import OfficialRatingFormat

# The fewest players in a group that gives a standing. A release stores only
# a size range, so these are the ranges that start at it or above. One that
# this version does not know, from a newer version's release, is too small.
GROUP_STANDING_MINIMUM: Final = 50
_LARGE_ENOUGH: Final = frozenset(SizeRange) - {SizeRange.FROM_20}
# A published number can be this much lower than the rating behind it.
MARGIN: Final = Decimal("0.05")

# The annotation's name on the player's RatingState: whether it counts now.
_COUNTED: Final = "counted"

# The two forms of an age band's name, such as "30 to 49" and "50 and over".
_AGE_BAND: Final = re.compile(r"(\d+) (?:to (\d+)|and over)")


class Standing(StrEnum):
    """Where a player stands among the players counted in their group."""

    TOP_25 = "top_25"
    TOP_50 = "top_50"
    MIDDLE_OR_BELOW = "middle_or_below"


class NoStanding(StrEnum):
    """Why a player has no standing. The first that fits is given."""

    UNDER_18 = "under_18"
    NOT_IN_RANKINGS = "not_in_rankings"
    DETAIL_HIDDEN = "detail_hidden"
    NOT_ESTABLISHED = "not_established"
    PROVISIONAL = "provisional"
    NOT_ENOUGH_PLAYERS = "not_enough_players"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupStanding:
    """A standing with its group and release, or only the reason for none."""

    standing: Standing | None = None
    group: str | None = None
    released_on: date | None = None
    reason: NoStanding | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupStandings:
    """A player's standing by age and by division, each apart (CS6)."""

    rating_format: "OfficialRatingFormat"
    age: GroupStanding
    division: GroupStanding


@dataclass(frozen=True, slots=True, kw_only=True)
class _Detail:
    """One detail of the player, with what the charts ask about it."""

    chart: CommunityChart
    setting: str
    old_enough: bool
    # The name of the player's group among these, or None.
    group_among: Callable[[Collection[str]], str | None] = field(repr=False)


def _no(reason: NoStanding) -> GroupStanding:
    return GroupStanding(reason=reason)


def _shown(privacy: PlayerPrivacy | None, setting: str) -> bool:
    return privacy is not None and getattr(privacy, setting) == Visibility.SIGNED_IN


def _band_of(age: int, names: Collection[str]) -> str | None:
    """The age band that holds ``age``, both ends checked: a chart can leave
    out a band between two others."""
    for name in names:
        ends = _AGE_BAND.fullmatch(name)
        if ends is None:
            continue
        first, last = ends.groups()
        if int(first) <= age and (last is None or age <= int(last)):
            return name
    return None


def _compared(rating: float, group: dict[str, Any]) -> Standing:
    """The rule of ADR 0168. It compares the numbers as they are written: in
    floats, a sum such as 3.9 plus 0.05 is not 3.95."""
    written = Decimal(repr(rating))
    if written >= Decimal(repr(group["middle_high"])) + MARGIN:
        return Standing.TOP_25
    if written >= Decimal(repr(group["median"])) + MARGIN:
        return Standing.TOP_50
    return Standing.MIDDLE_OR_BELOW


def _own_reason(
    detail: _Detail, privacy: PlayerPrivacy | None, state: RatingState | None
) -> NoStanding | None:
    """The first reason that is about the player, or None."""
    if not detail.old_enough:
        return NoStanding.UNDER_18
    if not _shown(privacy, "ranking_visibility"):
        return NoStanding.NOT_IN_RANKINGS
    if not _shown(privacy, detail.setting):
        return NoStanding.DETAIL_HIDDEN
    if state is None or not state.established:
        return NoStanding.NOT_ESTABLISHED
    if state.provisional:
        return NoStanding.PROVISIONAL
    return None


def _in_chart(
    detail: _Detail,
    state: RatingState,
    *,
    counted: bool,
    charts: Mapping[str, dict[str, Any]],
    released_on: date | None,
) -> GroupStanding:
    """The standing of a player with no reason of their own."""
    chart = charts.get(detail.chart)
    if chart is None:
        return _no(NoStanding.UNAVAILABLE)
    if chart["status"] == "sparse":
        return _no(NoStanding.NOT_ENOUGH_PLAYERS)
    groups = {group["name"]: group for group in chart["groups"]}
    name = detail.group_among(groups)
    if name is None:
        return _no(NoStanding.UNAVAILABLE)
    if groups[name]["size"] not in _LARGE_ENOUGH:
        return _no(NoStanding.NOT_ENOUGH_PLAYERS)
    # A rating of another engine or parameter version is not comparable (CS22).
    version = {
        "engine_version": state.engine_version,
        "parameters_version": state.parameter_fingerprint,
    }
    if chart["version"] != version or not counted:
        return _no(NoStanding.UNAVAILABLE)
    return GroupStanding(
        standing=_compared(
            shown_rating(state.rating, state.params_version), groups[name]
        ),
        group=name,
        released_on=released_on,
    )


def _details(player: Player, release_year: int) -> tuple[_Detail, _Detail]:
    """The player's age and division. A player whose birth year and month
    were removed has no age: they pass the check on it, are in no band, and
    are not counted."""
    year, month = player.birth_year, player.birth_month
    adult = True
    # As in ratings_by_age (CS7): nobody has had this year's birthday yet.
    age = None
    if year is not None and month is not None:
        adult = is_adult(year, month)
        age = age_on(year, month, date(release_year, 1, 1))
    division = player.gender_division
    return (
        _Detail(
            chart=CommunityChart.RATINGS_BY_AGE,
            setting="age_group_visibility",
            old_enough=adult and (age is None or age >= ADULT_AGE),
            group_among=lambda names: None if age is None else _band_of(age, names),
        ),
        _Detail(
            chart=CommunityChart.RATINGS_BY_DIVISION,
            setting="gender_division_visibility",
            old_enough=adult,
            group_among=lambda names: division if division in names else None,
        ),
    )


def group_standings(
    account: "_User", rating_format: "OfficialRatingFormat"
) -> GroupStandings:
    """Where ``account``'s Player stands by age and by division, in one
    official format.

    Three queries, and one for an Account with no Player, which has no rating.
    """
    player = Player.objects.filter(account=account).select_related("privacy").first()
    if player is None:
        none = _no(NoStanding.NOT_ESTABLISHED)
        return GroupStandings(rating_format=rating_format, age=none, division=none)
    state = (
        RatingState.objects.filter(player=player, rating_format=rating_format)
        .annotate(
            **{
                _COUNTED: Exists(
                    percentile_population(rating_format).filter(pk=OuterRef("pk"))
                )
            }
        )
        .first()
    )
    # Named columns, so that large_enough is never loaded (CS22).
    release = (
        CommunityRelease.objects.filter(cadence=ReleaseCadence.MONTHLY)
        .values("released_on", "charts")
        .first()
    )
    charts: dict[str, dict[str, Any]] = {}
    released_on = None
    if release is not None:
        released_on = release["released_on"]
        charts = {
            chart["chart"]: chart
            for chart in release["charts"]
            if chart["rating_format"] == rating_format
        }
    # With no release, any made this year would go by January 1 of it.
    dated = released_on or timezone.now().astimezone(UTC).date()
    # A Player with no privacy row counts as private.
    privacy = getattr(player, "privacy", None)

    def found(detail: _Detail) -> GroupStanding:
        reason = _own_reason(detail, privacy, state)
        if reason is not None or state is None:
            return _no(reason or NoStanding.NOT_ESTABLISHED)
        return _in_chart(
            detail,
            state,
            counted=getattr(state, _COUNTED),
            charts=charts,
            released_on=released_on,
        )

    age, division = map(found, _details(player, dated.year))
    return GroupStandings(rating_format=rating_format, age=age, division=division)
