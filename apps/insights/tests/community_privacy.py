"""A made-up community and the checks that no community chart breaks (#728).

``test_community_privacy.py`` runs the checks on the real release task and the
real answer, and then with a rule of ADR 0153 broken, when they must fail.

``CHARTS`` has one row for each chart. A new chart needs its row and nothing
else. The rows, the limits, and the true counts are written from the ADR and
read from the database here. Never take one from ``disclosure.py`` or
``community.py``: a check that shares the code under test proves nothing.

Each check raises ``AssertionError``.
"""

import json
import random
import re
import secrets
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from itertools import product
from math import inf
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final

import pytest
from django.conf import settings
from django.core.cache import cache
from django.db import models, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.module_loading import import_string
from ninja import NinjaAPI
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.events.tests.factories import EventFactory
from apps.insights import community
from apps.insights.models import CommunityRelease
from apps.insights.tests.community_data import SHOWN, matches, rate
from apps.matches.models import (
    OFFICIAL_RATING_FORMATS,
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.age import is_adult
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState

if TYPE_CHECKING:
    from apps.accounts.models import User

# Two releases in different weeks and months, and a day in the first's period.
FIRST_RELEASE: Final = date(2026, 6, 29)
SAME_PERIOD: Final = date(2026, 6, 30)
NEXT_RELEASE: Final = date(2026, 7, 6)

type Key = tuple[str, str | None]
type Chart = dict[str, Any]
type Change = Callable[[], object]


# The table of charts


@dataclass(frozen=True, kw_only=True)
class ChartRow:
    """What ADR 0153 says of one chart.

    A cell is the smallest group the chart could show. ``cell`` gives the one
    a counted rating or match is in, and ``cells`` the fixed list for a day.
    ``merges`` means that a shown group can hold several (CS14).
    """

    cell: Callable[[Any, date], str | None]
    cells: Callable[[date], Sequence[str]]
    of_matches: bool = False
    merges: bool = False
    # The settings a player must show, besides rankings (CS2). A chart with
    # one is a detail chart.
    settings: tuple[str, ...] = ()
    # CS11 and CS16.
    minimum: int = 0
    fewest_groups: int = 1

    @property
    def smallest_group(self) -> int:
        """CS10."""
        return 20 if self.settings else 10

    def needs(self, *, was_large_enough: bool) -> int:
        """CS12: how many players a group needs to show."""
        return 25 if self.settings and not was_large_enough else self.smallest_group


RATING_BANDS: Final = [f"{low / 2:.1f} to {low / 2 + 0.5:.1f}" for low in range(4, 16)]
AGE_BANDS: Final = [
    *(f"{low} to {high}" for low, high in ((18, 29), (30, 39), (40, 49))),
    *("50 to 59", "60 to 69", "70 and over"),
]
WEEKDAYS: Final = [
    f"{date(2026, 6, day):%A}".lower()
    for day in range(1, 8)  # From a Monday.
]
DIVISIONS: Final = ["mens", "womens"]
# How many players the community has in each state. Wyoming stands for all the
# empty ones.
STATES: Final = {
    "Florida": 33,
    "Georgia": 29,
    "Ohio": 28,
    "Texas": 26,
    "Utah": 5,
    "Iowa": 3,
    "Wyoming": 0,
}
NO_STATE: Final = "Ontario"


def _ends(name: str) -> tuple[float, float]:
    """The ends of a band: "3.0 to 4.0" or "60 and over"."""
    low, _, high = name.partition(" to ")
    return (float(low), float(high)) if high else (float(name.split()[0]), inf)


def _age_band(state: RatingState, day: date) -> str | None:
    """By the age on January 1 (CS7)."""
    birth_year = state.player.birth_year
    assert birth_year is not None
    age = day.year - birth_year - 1
    return next((band for band in reversed(AGE_BANDS) if age >= _ends(band)[0]), None)


def _if_adult(state: RatingState, day: date, cell: str) -> str | None:
    """By the age on the release day (CS3)."""
    player = state.player
    assert player.birth_year is not None
    assert player.birth_month is not None
    return cell if is_adult(player.birth_year, player.birth_month, day) else None


def _rating_band(state: RatingState) -> str:
    return RATING_BANDS[min(int(state.rating * 2) - 4, 11)]


def _months(day: date) -> list[str]:
    """The 12 months that end with ``day``'s."""
    last = day.year * 12 + day.month - 1
    return [
        f"{month // 12}-{month % 12 + 1:02}" for month in range(last - 11, last + 1)
    ]


CHARTS: Final[dict[str, ChartRow]] = {
    "rating_spread": ChartRow(
        cell=lambda state, day: _rating_band(state),
        cells=lambda day: RATING_BANDS,
        merges=True,
        minimum=50,
        fewest_groups=3,
    ),
    "ratings_by_age": ChartRow(
        cell=_age_band,
        cells=lambda day: AGE_BANDS,
        merges=True,
        settings=("age_group_visibility",),
        fewest_groups=3,
    ),
    "ratings_by_division": ChartRow(
        cell=lambda state, day: _if_adult(state, day, state.player.gender_division),
        cells=lambda day: DIVISIONS,
        settings=("gender_division_visibility",),
        fewest_groups=2,
    ),
    "players_by_state": ChartRow(
        cell=lambda state, day: _if_adult(state, day, state.player.region),
        cells=lambda day: list(STATES),
        settings=("city_region_visibility", "area_ranking_visibility"),
        fewest_groups=3,
    ),
    "matches_by_month": ChartRow(
        cell=lambda match, day: f"{match.played_on:%Y-%m}",
        cells=_months,
        of_matches=True,
        minimum=10,
    ),
    "matches_by_weekday": ChartRow(
        cell=lambda match, day: WEEKDAYS[match.played_on.weekday()],
        cells=lambda day: WEEKDAYS,
        of_matches=True,
        minimum=100,
    ),
    "matches_by_format": ChartRow(
        cell=lambda match, day: match.format,
        cells=lambda day: ["singles", "doubles"],
        of_matches=True,
        minimum=100,
    ),
}


# The community


@dataclass(frozen=True)
class Community:
    """124 counted adults, 49 of them in singles too, and 155 counted matches,
    and spare ones that no chart counts until a check changes them."""

    viewer: "User"
    # 30 players and 30 matches, enough to change every chart. With them, the
    # singles charts show too.
    batch: list[Player]
    batch_matches: list[Match]
    # One for the change that is made, one for a change that might have been.
    joiner: Player
    other_joiner: Player
    spare_match: Match = field(repr=False)


# Players by doubles band and by age band, and matches by month, up to June
# 2026, and by weekday. Exactly one month has fewer than 10, and one weekday.
BY_RATING: Final = (9, 10, 12, 0, 14, 0, 4, 5, 9, 25, 3, 33)
BY_AGE: Final = dict(zip((22, 35, 45, 55, 65, 75), (27, 9, 34, 26, 8, 20), strict=True))
# The singles players by age band and division: one under the spread's 50. The
# batch adds 15 aged 22 and 15 aged 45, which makes three age groups of 25 or
# more, and a second division of 25 or more.
SINGLES: Final = {
    (22, "mens"): 6,
    (22, "womens"): 6,
    (35, "mens"): 3,
    (35, "womens"): 2,
    (45, "mens"): 3,
    (45, "womens"): 3,
    (55, "mens"): 7,
    (55, "womens"): 7,
    (65, "mens"): 3,
    (65, "womens"): 2,
    (75, "mens"): 3,
    (75, "womens"): 4,
}
BY_MONTH: Final = (12, 14, 6, 15, 13, 16, 12, 14, 13, 15, 12, 13)
BY_WEEKDAY: Final = (24, 7, 22, 25, 24, 27, 26)


def _birth_year(age: int) -> int:
    return FIRST_RELEASE.year - age - 1


def _repeated[T](counts: Iterable[tuple[T, int]]) -> list[T]:
    return [value for value, count in counts for _ in range(count)]


def _day_in(month: str, weekday: int) -> date:
    first = date.fromisoformat(f"{month}-01")
    return first + timedelta((weekday - first.weekday()) % 7)


def _player(rating: float, age: int, state: str, division: str) -> Player:
    player: Player = PlayerFactory.create(
        birth_year=_birth_year(age),
        birth_month=1,
        region=state,
        gender_division=division,
    )
    rate(player, rating)
    return player


def make_community() -> Community:
    chance = random.Random(728)  # noqa: S311 - test data, not a secret
    ages, states = _repeated(BY_AGE.items()), _repeated(STATES.items())
    divisions = _repeated((("mens", 70), ("womens", 54)))
    weekdays = _repeated(enumerate(BY_WEEKDAY))
    for values in (ages, states, divisions, weekdays):
        chance.shuffle(values)
    ratings = _repeated((2.1 + band / 2, count) for band, count in enumerate(BY_RATING))
    in_singles: Counter[tuple[int, str]] = Counter()
    for rating, age, state, division in zip(
        ratings, ages, states, divisions, strict=True
    ):
        player = _player(rating, age, state, division)
        if in_singles[age, division] < SINGLES[age, division]:
            rate(player, 2.1 + in_singles.total() % 12 / 2, "singles")
            in_singles[age, division] += 1
    assert in_singles == SINGLES
    spares = [
        _player(6.6, age, "Georgia", division)
        for age, division in _repeated((((22, "womens"), 15), ((45, "mens"), 15)))
    ]
    for player in spares:
        rate(player, 3.1, "singles")
    joiners = [_player(3.1, 35, "Utah", "womens") for _ in range(2)]
    everyone: models.QuerySet[Any] = models.QuerySet(PlayerPrivacy)
    everyone.update(
        ranking_visibility=SHOWN,
        **{setting: SHOWN for row in CHARTS.values() for setting in row.settings},
    )
    everyone.filter(player__in=[*spares, *joiners]).update(
        ranking_visibility=Visibility.PRIVATE
    )

    months = _repeated(zip(_months(FIRST_RELEASE), BY_MONTH, strict=True))
    for number, (month, weekday) in enumerate(zip(months, weekdays, strict=True)):
        kind = "singles" if number % 7 in (1, 4) else "doubles"
        matches(1, _day_in(month, weekday), format=kind)
    pending = matches(31, _day_in("2026-03", 2), status=MatchStatus.PENDING)
    return Community(
        UserFactory.create(), spares, pending[1:], joiners[0], joiners[1], pending[0]
    )


@contextmanager
def undone() -> Iterator[None]:
    """Undo every change made inside."""
    with transaction.atomic():
        yield
        transaction.set_rollback(True)


def change(rows: models.Model | Sequence[models.Model], **values: Any) -> None:
    """Write as raw SQL would: ratings and matches refuse a bulk change."""
    rows = [rows] if isinstance(rows, models.Model) else rows
    query: models.QuerySet[Any] = models.QuerySet(type(rows[0])).filter(
        pk__in=[row.pk for row in rows]
    )
    assert query.update(**values) == len(rows)


def set_privacy(players: Player | Sequence[Player], **values: str) -> None:
    players = [players] if isinstance(players, Player) else players
    change([player.privacy for player in players], **values)


def join(player: Player, rating: float) -> None:
    change(RatingState.objects.get(player=player), rating=rating)
    set_privacy(player, ranking_visibility=SHOWN)


leave = partial(set_privacy, ranking_visibility=Visibility.PRIVATE)


# Releases, and the truth behind them


@dataclass(frozen=True)
class Release:
    day: date
    # As stored, which is all that the answer can show.
    charts: dict[Key, Chart]
    truth: dict[Key, Counter[str | None]]
    # The groups that were large enough in the release before (CS12).
    kept: dict[Key, Collection[str]] = field(default_factory=dict)


def publish(day: date, *, fresh: bool = False) -> None:
    """Run every release task of the beat schedule on ``day``. ``fresh``
    forgets the releases before it."""
    if fresh:
        CommunityRelease.objects.all().delete()
    tasks = {
        str(entry["task"])
        for entry in settings.CELERY_BEAT_SCHEDULE.values()
        if str(entry["task"]).startswith("apps.insights.tasks.")
    }
    assert tasks
    clock = SimpleNamespace(now=lambda: datetime.combine(day, time(5, 5), UTC))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(community, "timezone", clock)
        for task in sorted(tasks):
            import_string(task).apply(throw=True)
    # on_commit does not run in a test's transaction.
    cache.clear()


def released(day: date, *, fresh: bool = False) -> Release:
    kept: dict[Key, Collection[str]] = {}
    for release in CommunityRelease.objects.all() if not fresh else ():
        for name, groups in release.large_enough.items():
            chart, _, rating_format = name.partition(":")
            kept[chart, rating_format or None] = groups
    publish(day, fresh=fresh)
    charts = {
        (chart["chart"], chart["rating_format"]): chart
        # The weekly charts first.
        for release in CommunityRelease.objects.order_by("-cadence")
        for chart in release.charts
    }
    return Release(day, charts, true_counts(day), kept)


def _counted_ratings() -> list[RatingState]:
    """CS1, read from the rows."""
    states = RatingState.objects.select_related("player__privacy", "player__account")
    return [
        state
        for state in states.order_by("pk")
        if state.established
        and state.calculated_as_of is not None
        and state.live_updates_since_recalculation == 0
        and state.player.account is not None
        and state.player.account.is_active
        and state.player.birth_year is not None
        and state.player.birth_month is not None
        and state.player.privacy.ranking_visibility == SHOWN
    ]


def _counted_matches() -> list[Match]:
    """CS4, read from the rows."""
    flags = MatchFlag.objects.filter(
        reason=FlagReason.POSSIBLE_DUPLICATE, resolved_at=None
    )
    held = {pk for flag in flags for pk in (flag.match_id, flag.duplicate_of_id)}
    return [
        match
        for match in Match.objects.order_by("pk")
        if match.status == MatchStatus.CONFIRMED and match.pk not in held
    ]


def true_counts(day: date) -> dict[Key, Counter[str | None]]:
    """The exact count of every cell that a chart may count (CS1 to CS4)."""
    counts: dict[Key, Counter[str | None]] = {}
    ratings, played = _counted_ratings(), _counted_matches()
    for name, row in CHARTS.items():
        if row.of_matches:
            counts[name, None] = Counter(row.cell(match, day) for match in played)
            continue
        for rating_format in ("singles", "doubles"):
            counts[name, rating_format] = Counter(
                row.cell(state, day)
                for state in ratings
                if state.rating_format == rating_format
                and all(
                    getattr(state.player.privacy, setting) == SHOWN
                    for setting in row.settings
                )
            )
    return counts


# Changes to one player or one match


def one_row_changes(community: Community) -> list[Change]:
    """One counted player or match moved to each other cell, added, or
    removed. ``community.joiner`` is left alone.

    Each change costs a release, so none leaves the community as it is, and
    only doubles players change their age, state, or division. Some of them
    play singles too, and with the players who leave they are enough for the
    singles charts: ``check_hidden_counts`` fails when a change is missing.
    """
    changes: list[Change] = []
    in_band: dict[tuple[str, str], RatingState] = {}
    in_age: dict[str | None, Player] = {}
    in_state: dict[str, Player] = {}
    in_division: dict[str, Player] = {}
    for state in _counted_ratings():
        in_band.setdefault((state.rating_format, _rating_band(state)), state)
        if state.rating_format == "doubles":
            in_age.setdefault(_age_band(state, FIRST_RELEASE), state.player)
            in_state.setdefault(state.player.region, state.player)
            in_division.setdefault(state.player.gender_division, state.player)
    ratings = [2.1 + band / 2 for band in range(12)]
    # A move out of a shown group changes the spread, and tells nothing of
    # another chart. So the next band up and down is enough.
    changes += [
        partial(change, state, rating=rating)
        for state, rating in product(in_band.values(), ratings)
        if 0 < abs(state.rating - rating) < 0.9
    ]
    changes += [
        partial(change, player, birth_year=_birth_year(age))
        for player, age in product(in_age.values(), BY_AGE)
        if player.birth_year != _birth_year(age)
    ]
    changes += [
        partial(change, player, region=region)
        for player, region in product(in_state.values(), [*STATES, NO_STATE])
        if player.region != region
    ]
    changes += [
        partial(change, player, gender_division=division)
        for player, division in product(in_division.values(), DIVISIONS)
        if player.gender_division != division
    ]
    changes += [partial(leave, state.player) for state in in_band.values()]
    changes += [partial(join, community.other_joiner, rating) for rating in ratings]

    months = sorted({*_months(FIRST_RELEASE), *_months(NEXT_RELEASE)})
    days = [_day_in(month, number % 7) for number, month in enumerate(months)]
    days += [_day_in("2026-04", weekday) for weekday in range(7)]
    changes += [
        partial(
            change,
            community.spare_match,
            status=MatchStatus.CONFIRMED,
            played_on=day,
            format=kind,
            rating_format=kind,
        )
        for day, kind in product(days, ("singles", "doubles"))
    ]
    in_cell = {
        (name, row.cell(match, FIRST_RELEASE)): match
        for match in _counted_matches()
        for name, row in CHARTS.items()
        if row.of_matches
    }
    changes += [
        partial(change, match, status=MatchStatus.VOIDED) for match in in_cell.values()
    ]
    return changes


def one_player_changes(community: Community) -> list[Change]:
    """Changes between two releases: one player joins or leaves rankings."""
    in_band = {
        _rating_band(state): state.player
        for state in _counted_ratings()
        if state.rating_format == "doubles"
    }
    return [
        *(partial(join, community.joiner, rating) for rating in (2.1, 5.1)),
        *(partial(leave, in_band[RATING_BANDS[band]]) for band in (4, 9)),
    ]


# The checks


def check_every_chart_has_a_row(charts: Iterable[Key], served: Sequence[str]) -> None:
    missing = ({name for name, _ in charts} | set(served)) - set(CHARTS)
    assert not missing, f"no row in CHARTS: {missing}"


def _cells_in(row: ChartRow, group: str, day: date) -> list[str]:
    """The cells a shown group holds."""
    cells = row.cells(day)
    if row.merges:
        low, high = _ends(group)
        cells = [c for c in cells if low <= _ends(c)[0] and _ends(c)[1] <= high]
    else:
        cells = [cell for cell in cells if cell == group]
    assert cells, f"unknown group: {group}"
    return cells


def _range(group: Chart) -> tuple[float, float]:
    """The lowest and highest count a reader can take from a shown group."""
    if "size" in group:
        low, _, high = group["size"].replace(",", "").partition(" to ")
        return (int(low), int(high)) if high else (int(low.split()[0]), inf)
    if group["count"]["at_least"] is None:
        return 0, group["count"]["fewer_than"] - 1
    return group["count"]["at_least"], group["count"]["at_least"] + 9


def _rounded(count: int) -> dict[str, int | None]:
    if count < 10:
        return {"at_least": None, "fewer_than": 10}
    return {"at_least": count // 10 * 10, "fewer_than": None}


def _most_groups(row: ChartRow, counts: Sequence[int]) -> int:
    """How many groups a first release can show (CS12, CS14, CS15)."""
    if row.of_matches:
        return len(counts)
    limit = row.needs(was_large_enough=False)
    if row.merges:
        groups = held = 0
        for count in counts:
            held += count
            if held >= limit:
                groups, held = groups + 1, 0
        return groups
    large = sum(count >= limit for count in counts)
    # The division chart shows both or neither. Another hides a second group.
    return large if large == len(counts) or row.fewest_groups == 2 else large - 1


def check_sizes(release: Release) -> None:
    """CS10, CS11, CS13, CS16, CS17, and CS20, against the true counts."""
    assert release.charts, "nothing was released"
    for key, chart in release.charts.items():
        row, truth = CHARTS[key[0]], release.truth[key]
        total = sum(truth[cell] for cell in row.cells(release.day))
        if chart["status"] == "sparse":
            assert "groups" not in chart, f"{key}: a sparse chart shows groups"
            expected = {"so_far": _rounded(total), "minimum": row.minimum}
            assert chart["progress"] == (expected if total < row.minimum else None), (
                f"{key}: wrong progress"
            )
            assert total < row.minimum or (
                _most_groups(row, [truth[cell] for cell in row.cells(release.day)])
                < row.fewest_groups
            ), f"{key}: sparse with enough groups"
            continue
        groups = chart["groups"]
        assert total >= row.minimum, f"{key}: shown under its minimum"
        assert len(groups) >= row.fewest_groups, f"{key}: shown with too few groups"
        for group in groups:
            name = f"{key}, {group['name']}"
            size = sum(truth[c] for c in _cells_in(row, group["name"], release.day))
            if not row.of_matches:
                assert size >= row.smallest_group, f"{name}: a small group shows"
            if row.settings:
                low, high = _range({"size": group["size"]})
                assert low <= size <= high, f"{name}: wrong size"
                assert "count" not in group, f"{name}: a detail chart shows a count"
            else:
                assert group["count"] == _rounded(size), f"{name}: wrong count"


def _hidden(row: ChartRow, chart: Chart, day: date) -> list[str]:
    """The cells whose count the chart does not show."""
    shown = {
        group["name"]
        for group in chart.get("groups", ())
        if "size" in group or group["count"]["at_least"] is not None
    }
    return [cell for cell in row.cells(day) if cell not in shown]


def _total(key: Key, chart: Chart) -> tuple[float, float]:
    """The lowest and highest total a reader can take from a chart."""
    row = CHARTS[key[0]]
    if chart["status"] == "published":
        ranges = [_range(group) for group in chart["groups"]]
    elif chart["progress"] is not None:
        ranges = [_range({"count": chart["progress"]["so_far"]})]
    else:
        ranges = [(row.minimum, inf)]
    # A detail chart leaves out the players who hide the detail.
    most = inf if row.settings else sum(high for _, high in ranges)
    return sum(low for low, _ in ranges), most


def totals_meet(release: Release, one: Key, other: Key) -> bool:
    """ADR 0153's accepted case for two charts: they count the same players or
    matches, and leave only one possible total."""
    if one == other or one[1] != other[1]:
        return False
    if CHARTS[one[0]].of_matches != CHARTS[other[0]].of_matches:
        return False
    (low, high), (other_low, other_high) = (
        _total(key, release.charts[key]) for key in (one, other)
    )
    return max(low, other_low) == min(high, other_high)


def accepted_over_two(
    history: Sequence[Release], key: Key, index: int, cell: str
) -> bool:
    """ADR 0153's accepted cases for two releases of a player chart, for a
    ``cell`` that the release at ``index`` hides. It is in a merged group
    whose name is in only one of them. Or it is itself a group that appears or
    disappears, and has one player fewer than it needed."""
    row = CHARTS[key[0]]
    if len(history) != 2 or row.of_matches:
        return False
    release = history[index]
    before, after = (
        {group["name"] for group in each.charts[key].get("groups", ())}
        for each in history
    )
    in_one = before ^ after
    if cell in in_one:
        needed = row.needs(was_large_enough=cell in release.kept.get(key, ()))
        if release.truth[key][cell] == needed - 1:
            return True
    return row.merges and any(
        cell in cells
        for group in in_one
        if len(cells := _cells_in(row, group, release.day)) > 1
    )


def hidden_cells(history: Sequence[Release]) -> set[tuple[int, Key, str]]:
    """Each hidden count, with the number of the release that hides it."""
    return {
        (index, key, cell)
        for index, release in enumerate(history)
        for key, chart in release.charts.items()
        for cell in _hidden(CHARTS[key[0]], chart, release.day)
    }


def _same(one: Sequence[Release], other: Sequence[Release], key: Key) -> bool:
    return all(a.charts[key] == b.charts[key] for a, b in zip(one, other, strict=True))


def check_hidden_counts(
    history: Sequence[Release], others: Sequence[Sequence[Release]]
) -> Counter[str]:
    """No hidden count follows from any pair of charts, in one release or over
    two.

    For each hidden count of a chart, and for that chart alone and with each
    other one, ``others`` must hold a community with a different count there
    that gives exactly the same charts. The case accepted over two releases
    excuses only what a chart gives away on its own, never what a second one
    adds. Returns how many it checked, and how many each accepted case excused.
    """
    result: Counter[str] = Counter()
    leaks: list[str] = []
    keys = list(history[0].charts)
    same = {
        key: [other for other in others if _same(history, other, key)] for key in keys
    }
    same_ids = {key: {id(other) for other in same[key]} for key in keys}
    for index, key, cell in sorted(hidden_cells(history), key=str):
        true = history[index].truth[key][cell]
        witnesses = {
            id(other) for other in same[key] if other[index].truth[key][cell] != true
        }
        for second in keys:
            result["checked"] += 1
            if witnesses & same_ids[second]:
                continue
            if any(totals_meet(release, key, second) for release in history):
                result["totals meet"] += 1
            elif not witnesses and accepted_over_two(history, key, index, cell):
                result["two releases"] += 1
            else:
                leaks.append(f"{key}, {cell}, with {second}")
    assert result["checked"], "no hidden count to check"
    assert not leaks, f"a hidden count can be worked out: {leaks}"
    return result


def _delete_ratings(players: Sequence[Player]) -> None:
    models.QuerySet(RatingState).filter(player__in=players).delete()


def _change_ratings(players: Sequence[Player], **values: Any) -> None:
    models.QuerySet(RatingState).filter(player__in=players).update(**values)


def _delete_accounts(players: Sequence[Player]) -> None:
    for player in players:
        account = player.account
        assert account is not None
        delete_account(account, actor=account)


UNDER_18: Final = _birth_year(16)


def _turn_16(players: Sequence[Player]) -> None:
    """Rankings are off before 18."""
    change(players, birth_year=UNDER_18)
    leave(players)


def _hold(held: Sequence[Match]) -> None:
    for match, other in zip(held[::2], held[1::2], strict=True):
        MatchFlag.objects.create(
            match=match, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=other
        )


# Why no player chart counts a player (CS1, CS3, CS5).
LEFT_OUT: Final[dict[str, Callable[[Sequence[Player]], object]]] = {
    "left rankings": leave,
    "under 18": _turn_16,
    "inactive": lambda players: change(
        [player.account for player in players if player.account], is_active=False
    ),
    "deleted": _delete_accounts,
    "provisional": partial(_change_ratings, live_updates_since_recalculation=1),
    "not established": partial(_change_ratings, established=False),
    "without a birth year": partial(change, birth_year=None),
    "without a birth month": partial(change, birth_month=None),
}
# Why no match chart counts a match (CS4).
MATCHES_LEFT_OUT: Final[dict[str, Callable[[Sequence[Match]], object]]] = {
    "pending": partial(change, status=MatchStatus.PENDING),
    "disputed": partial(change, status=MatchStatus.DISPUTED),
    "voided": partial(change, status=MatchStatus.VOIDED),
    "held": _hold,
}


def _play(players: Sequence[Player], played: Sequence[Match]) -> None:
    """Four of the players in each match."""
    rows: models.QuerySet[Any] = models.QuerySet(MatchParticipant)
    rows.bulk_create(
        MatchParticipant(
            match=match, player=players[(first + seat) % len(players)], team=team
        )
        for first, match in enumerate(played)
        for seat, team in enumerate((Team.A, Team.A, Team.B, Team.B))
    )


def check_left_out(community: Community) -> None:
    """A batch that a chart must not count changes nothing in it, and the same
    batch, counted, changes every chart that may count it. A match chart
    still counts a match of players whom no player chart counts."""

    def charts_after(*steps: Change) -> dict[Key, Chart]:
        with undone():
            set_privacy(community.batch, ranking_visibility=SHOWN)
            change(community.batch_matches, status=MatchStatus.CONFIRMED)
            for step in steps:
                step()
            return released(FIRST_RELEASE, fresh=True).charts

    def differ(one: dict[Key, Chart], other: dict[Key, Chart]) -> set[Key]:
        return {key for key in one if one[key] != other[key]}

    players, played = community.batch, community.batch_matches
    counted = charts_after()
    without = charts_after(
        partial(_delete_ratings, players),
        models.QuerySet(Match).filter(pk__in=[match.pk for match in played]).delete,
    )
    of_players = {key for key in counted if not CHARTS[key[0]].of_matches}
    assert differ(counted, without) == set(counted), "a counted batch changes nothing"
    for reason, leave_out in LEFT_OUT.items():
        changed = differ(charts_after(partial(leave_out, players)), without)
        assert not changed & of_players, f"counts players who are {reason}: {changed}"
    for reason, leave_match_out in MATCHES_LEFT_OUT.items():
        changed = differ(charts_after(partial(leave_match_out, played)), without)
        assert changed == of_players, f"counts matches that are {reason}: {changed}"

    # CS4: a match counts whoever played it, and in every doubles category.
    still_counted: dict[str, list[Change]] = {
        f"of players who are {reason}": [
            partial(_play, players, played),
            partial(leave_out, players),
        ]
        for reason, leave_out in LEFT_OUT.items()
    }
    for category in sorted(set(RatingFormat) - OFFICIAL_RATING_FORMATS):
        values = {"format": MatchFormat.DOUBLES, "rating_format": category}
        still_counted[f"in {category}"] = [partial(change, played, **values)]
    for which, steps in still_counted.items():
        changed = differ(charts_after(*steps), counted) - of_players
        assert not changed, f"skips matches {which}: {changed}"

    # A detail setting takes a player out of the charts that read it, and of
    # no other. CS3's own check of the age does so in every detail chart.
    details = {key for key in counted if CHARTS[key[0]].settings}
    hiding: list[tuple[str, Change, set[Key]]] = [
        (
            setting,
            partial(set_privacy, players, **{setting: Visibility.PRIVATE}),
            {key for key in details if setting in CHARTS[key[0]].settings},
        )
        for row in CHARTS.values()
        for setting in row.settings
    ]
    hiding.append(("age", partial(change, players, birth_year=UNDER_18), details))
    for hidden, step, leaves in hiding:
        after = charts_after(step)
        changed = differ(after, without) & leaves
        assert not changed, f"counts a hidden {hidden}: {changed}"
        others = differ(after, counted) & (of_players - leaves)
        assert not others, f"a hidden {hidden} changes another chart: {others}"


# Every key the answer may have. A chart of details adds none to these.
CHART_KEYS: Final = {
    *("chart", "rating_format", "status", "released_on", "methods_version"),
    *("demonstration", "progress", "groups", "note"),
}
GROUP_KEYS: Final = {
    *("name", "rating_from", "rating_to", "count"),
    *("size", "median", "middle_low", "middle_high"),
}


def read_answer(viewer: "User") -> dict[str, Any]:
    client = Client()
    client.force_login(viewer)
    response = client.get(reverse("api-v1:get_community_insights"))
    assert response.status_code == 200, response.content
    answer: dict[str, Any] = response.json()
    return answer


def check_answer(answer: dict[str, Any], served: Sequence[str]) -> None:
    """CS22: the answer holds what the release published, and no more."""
    assert set(answer) == {"charts"}, "an unknown key in the answer"
    found = {
        (chart["chart"], chart["rating_format"]): chart for chart in answer["charts"]
    }
    expected: set[Key] = set()
    for release in CommunityRelease.objects.all():
        for stored in release.charts:
            key = (stored["chart"], stored["rating_format"])
            if stored["chart"] not in served:
                continue
            expected.add(key)
            chart = found[key]
            assert set(chart) <= CHART_KEYS, f"{key}: an unknown key"
            groups = [
                {name: value for name, value in group.items() if value is not None}
                for group in chart["groups"]
            ]
            assert all(set(group) <= GROUP_KEYS for group in groups), (
                f"{key}: an unknown key in a group"
            )
            published = {
                "progress": None,
                # A sparse chart has none.
                "note": None,
                **stored,
                "groups": stored.get("groups", []),
                "released_on": release.released_on.isoformat(),
                "methods_version": release.methods_version,
            }
            # Every key but the version, which is never returned.
            left_out = set(published) - {"version"} - set(chart)
            assert not left_out, f"{key}: {left_out} is published and not answered"
            for name, value in {**chart, "groups": groups}.items():
                assert value == published[name], f"{key}: {name} is not as published"
            name = ":".join(filter(None, key))
            check_no_hidden_text(chart, stored, release.large_enough.get(name, ()))
    assert set(found) == expected, "a chart that is not released"


def check_no_hidden_text(
    chart: Chart, stored: Chart, large_enough: Iterable[str]
) -> None:
    """No text of ``chart`` holds a version, or the name of a group that was
    large enough and is hidden, even one that the release stored there."""
    shown = {group["name"] for group in stored.get("groups", ())}
    # The names of the groups are as published, and one can hold another.
    text = json.dumps({**chart, "groups": []})
    for version in (stored.get("version") or {}).values():
        assert version not in text, "an engine or parameter version in the answer"
    for name in set(large_enough) - shown:
        assert name not in text, "the name of a hidden group in the answer"


def visibility_settings() -> list[str]:
    """Every privacy setting that hides something, a new one included."""
    return [
        field.name
        for field in PlayerPrivacy._meta.concrete_fields
        if field.choices == Visibility.choices
    ]


def check_same_for_everyone(community: Community) -> None:
    """CS24: a player's own Account, rating, settings, and age change nothing."""
    names = visibility_settings()
    of_charts = {name for row in CHARTS.values() for name in row.settings}
    assert {"ranking_visibility", *of_charts} <= set(names), "a setting is missing"
    shown = dict.fromkeys(names, SHOWN)
    hidden = dict.fromkeys(names, Visibility.PRIVATE)
    player, minor = _counted_ratings()[0].player, community.batch[0]
    assert player.account
    assert minor.account
    settings_of_player = {
        "everything shown": shown,
        "everything private": hidden,
        **{f"private {name}": shown | {name: hidden[name]} for name in names},
    }

    def read_all() -> Iterator[tuple[str, dict[str, Any]]]:
        yield "no player", read_answer(community.viewer)
        yield "under 18", read_answer(minor.account)
        for viewer, values in settings_of_player.items():
            set_privacy(player, **values)
            yield viewer, read_answer(player.account)

    with undone():
        change(minor, birth_year=UNDER_18)
        publish(FIRST_RELEASE, fresh=True)
        first = read_answer(community.viewer)
        assert first["charts"], "nothing was released"
        different = set()
        for clear in (cache.clear, lambda: None):
            clear()
            for viewer, answer in read_all():
                if answer != first:
                    different.add(viewer)
                clear()
    assert not different, f"the answer is not the same for everyone: {different}"


def check_not_live(community: Community) -> None:
    """CS21: nothing that happens later in a period changes the answer."""
    with undone():
        publish(FIRST_RELEASE, fresh=True)
        before = read_answer(community.viewer)
        assert before["charts"], "nothing was released"
        set_privacy(community.batch, ranking_visibility=SHOWN)
        change(community.batch_matches, status=MatchStatus.CONFIRMED)
        publish(SAME_PERIOD)
        assert read_answer(community.viewer) == before, "the answer changed in a period"


# Send these to every operation: some need them, and the others ignore them.
QUERY: Final = {"year": "2026", "month": "6", "format": "doubles"}


def insights_operations(api: NinjaAPI) -> list[tuple[str, str]]:
    """The method and path of every Insights operation of ``api``, one that is
    left out of the OpenAPI document included."""
    root = reverse(f"{api.urls_namespace}:api-root")
    return [
        (method, path)
        for router in api._get_bound_routers()
        for route, view in router.path_operations.items()
        for path in [re.sub("/+", "/", f"{root}/{router.prefix}/{route}")]
        for operation in view.operations
        if operation.view_func.__module__.startswith("apps.insights")
        or "insights" in path.split("/")
        for method in operation.methods
    ]


def _partner_token() -> str:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope=" ".join(Scope),
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def _event_played(account: "User") -> str:
    """The OPEN Code of an Event that ``account`` has a counted match in."""
    event = EventFactory.create()
    [match] = matches(1, FIRST_RELEASE, event=event)
    MatchParticipant.objects.create(
        match=match, player=PlayerFactory.create(account=account), team=Team.A
    )
    return str(event.public_code)


def check_sign_in(api: NinjaAPI, account: "User") -> list[str]:
    """CS23, for the personal insights too. Returns the paths it checked.

    ``account`` must have no Player: it gets one, in a match of the Event
    that fills ``{code}``. Else that operation would answer 404 to anyone.
    """
    client = Client()
    client.force_login(account)
    session = {"X-Session-Token": str(client.session.session_key)}
    partner = {"Authorization": f"Bearer {_partner_token()}"}
    operations = insights_operations(api)
    assert operations, "no Insights operation found"
    code = _event_played(account)

    def status(client: Client, headers: dict[str, str] | None = None) -> int:
        url = path.replace("{code}", code)
        answer = client.generic(method, url, headers=headers, query_params=QUERY)
        if answer.status_code == 200:
            assert "no-store" in answer.get("Cache-Control", ""), (
                f"{path} can be stored"
            )
        return int(answer.status_code)

    for method, path in operations:
        assert status(client) == 200, f"{method} {path} refuses a player"
        assert status(Client(), session) == 200, f"{method} {path} refuses a player"
        assert status(Client()) == 401, f"{method} {path} is open signed out"
        to_partner = status(Client(), partner)
        assert to_partner == 401, f"{method} {path} is open to a partner ({to_partner})"
    with undone():
        change(account, is_active=False)
        for method, path in operations:
            for refused in (status(client), status(Client(), session)):
                assert refused == 401, f"{method} {path} is open to an inactive Account"
    return [path for _, path in operations]
