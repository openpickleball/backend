"""A made-up community and the checks that no community chart breaks (#728).

``test_community_privacy.py`` runs the checks on the real release task and the
real answer, and then with a rule of ADR 0153 broken, when they must fail.

``CHARTS`` has one row for each chart. A new chart needs its row and nothing
else. The rows, the limits, and the true counts are written from the ADR and
read from the database here. Never take one from ``disclosure.py`` or
``community.py``: a check that shares the code under test proves nothing.

Each check raises ``AssertionError``.
"""

import hashlib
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
from apps.insights.tests.community_data import (
    SHOWN,
    matches,
    play_game,
    rate,
    record,
    store_update,
)
from apps.matches.models import (
    OFFICIAL_RATING_FORMATS,
    FlagReason,
    Game,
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
from apps.ratings.models import MatchUpdate, RatingState
from apps.ratings.tests.factories import make_replay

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
    # A chart of predicted matches, which shows rates too (ADR 0164).
    predicted: bool = False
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
        return 20 if self.settings or self.predicted else 10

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


CHANCES: Final = [f"{low} to {low + 10}" for low in range(0, 100, 10)]


def _team_counted(match: Match) -> Team:
    """ADR 0164: by the last bit of the first byte of the code's SHA-256."""
    first = hashlib.sha256(match.public_code.encode()).digest()[0]
    return Team.B if first % 2 else Team.A


def _team_a_chance(match: Match) -> float | None:
    """From a replay's row in overall singles or doubles, for a match with a
    winner."""
    chances = [
        row.win_probability_a
        for row in match.rating_updates.all()
        if row.replay_id is not None and row.rating_format in OFFICIAL_RATING_FORMATS
    ]
    assert len(chances) <= 1
    decided = any(game.team_a_score != game.team_b_score for game in match.games.all())
    return chances[0] if chances and decided else None


def _chance_group(chance: float) -> str:
    return CHANCES[min(int(chance * 10), 9)]


def _live_chance(match: Match, day: date) -> str | None:
    chance = _team_a_chance(match)
    if chance is None:
        return None
    return _chance_group(chance if _team_counted(match) == Team.A else 1 - chance)


def _lower_chance(match: Match, day: date) -> str | None:
    """None for an even match too."""
    chance = _team_a_chance(match)
    if chance is None or round(chance, 9) == 0.5:
        return None
    return _chance_group(min(chance, 1 - chance))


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
    "live_predictions": ChartRow(
        cell=_live_chance,
        cells=lambda day: CHANCES,
        of_matches=True,
        predicted=True,
        minimum=200,
    ),
    "upset_rate": ChartRow(
        cell=_lower_chance,
        cells=lambda day: CHANCES[:5],
        of_matches=True,
        predicted=True,
        minimum=200,
    ),
}


# The community


@dataclass(frozen=True)
class Community:
    """124 counted adults, 49 of them in singles too, and 210 counted matches,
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
BY_MONTH: Final = (17, 19, 6, 20, 18, 21, 17, 19, 18, 20, 17, 18)
BY_WEEKDAY: Final = (33, 7, 31, 34, 33, 37, 35)
# The same matches by the chance of the team the live predictions count, and
# the even ones. Under 20 are hidden: here five live groups, and one of upsets.
BY_CHANCE: Final = {
    **{0.05: 5, 0.15: 9, 0.25: 17, 0.35: 31, 0.45: 33, 0.5: 4},
    **{0.55: 39, 0.65: 34, 0.75: 18, 0.85: 14, 0.95: 6},
}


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


def _predict(played: Sequence[Match], chances: Sequence[float]) -> None:
    """One replay's chance for each match, for the team that counts. That team
    wins about as often as it should. Each match was recorded on the day it was
    played, all of them before the first release."""
    replay = make_replay()
    seen: Counter[float] = Counter()
    for match, chance in zip(played, chances, strict=True):
        record(match, match.played_on)
        team = _team_counted(match)
        seen[chance] += 1
        won = int(seen[chance] * chance) > int((seen[chance] - 1) * chance)
        play_game(match, team if won else _other(team))
        store_update(match, chance if team == Team.A else 1 - chance, replay)


def _other(team: Team) -> Team:
    return Team.B if team == Team.A else Team.A


def make_community() -> Community:
    chance = random.Random(728)  # noqa: S311 - test data, not a secret
    ages, states = _repeated(BY_AGE.items()), _repeated(STATES.items())
    divisions = _repeated((("mens", 70), ("womens", 54)))
    weekdays = _repeated(enumerate(BY_WEEKDAY))
    chances = _repeated(BY_CHANCE.items())
    for values in (ages, states, divisions, weekdays, chances):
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
    played: list[Match] = []
    for number, (month, weekday) in enumerate(zip(months, weekdays, strict=True)):
        kind = "singles" if number % 7 in (1, 4) else "doubles"
        played += matches(1, _day_in(month, weekday), format=kind)
    pending = matches(31, _day_in("2026-03", 2), status=MatchStatus.PENDING)
    # The spare match is in a group that both prediction charts hide, so the
    # other match charts change without them.
    batch = _repeated(((0.35, 15), (0.65, 15)))
    _predict([*played, *pending], [*chances, 0.05, *batch])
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
        # The weekly charts first, and the monthly ones last.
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
        for match in Match.objects.order_by("pk").prefetch_related(
            "games", "rating_updates"
        )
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


def _give_chance(match: Match, chance: float) -> None:
    """``chance`` for the team that the live predictions count."""
    chance_a = chance if _team_counted(match) == Team.A else 1 - chance
    rows: models.QuerySet[Any] = models.QuerySet(MatchUpdate).filter(match=match)
    assert rows.update(win_probability_a=chance_a) == 1


def _swap_teams(match: Match) -> None:
    """As if the two teams were sent the other way around. The live
    predictions then count the other team, and the upset rate the same one."""
    rows: models.QuerySet[Any] = models.QuerySet(MatchUpdate).filter(match=match)
    assert rows.update(win_probability_a=1 - models.F("win_probability_a")) == 1
    games: models.QuerySet[Any] = models.QuerySet(Game).filter(match=match)
    games.update(
        team_a_score=models.F("team_b_score"), team_b_score=models.F("team_a_score")
    )


def _add_with_chance(match: Match, chance: float) -> None:
    change(match, status=MatchStatus.CONFIRMED)
    _give_chance(match, chance)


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

    # One match in another chance group: the next one up or down, or the
    # other team's.
    of_chance = {
        cell: match for (name, cell), match in in_cell.items() if name in PREDICTED
    }
    chances = [chance for chance in BY_CHANCE if chance != 0.5]
    changes += [
        partial(_give_chance, match, chance)
        for (cell, match), chance in product(of_chance.items(), chances)
        if cell is not None
        and abs(CHANCES.index(cell) - CHANCES.index(_chance_group(chance))) == 1
    ]
    changes += [partial(_swap_teams, match) for match in of_chance.values()]
    changes += [
        partial(_add_with_chance, community.spare_match, chance) for chance in BY_CHANCE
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

PREDICTED: Final = {name for name, row in CHARTS.items() if row.predicted}


def _count(group: Chart) -> dict[str, int | None]:
    """The rounded count of a group. A prediction group calls it ``matches``."""
    count: dict[str, int | None] = group["matches" if "matches" in group else "count"]
    return count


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
    count = _count(group)
    if count["at_least"] is None:
        assert count["fewer_than"] is not None
        return 0, count["fewer_than"] - 1
    return count["at_least"], count["at_least"] + 9


def _rounded(count: int, minimum: int = 10) -> dict[str, int | None]:
    if count < minimum:
        return {"at_least": None, "fewer_than": minimum}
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
                assert _count(group) == _rounded(size, row.smallest_group), (
                    f"{name}: wrong count"
                )
            if row.predicted:
                rates = {group["percentage"] is None, group["mean_chance"] is None}
                assert rates == {size < row.smallest_group}, f"{name}: wrong rates"
        if row.predicted:
            # ADR 0164: the number follows from the groups that show.
            in_groups = sum(_count(group)["at_least"] or 0 for group in groups)
            least = max(row.minimum, in_groups)
            assert chart["matches"] == _rounded(least), f"{key}: wrong total"
            assert least <= total, f"{key}: more than the matches there are"


def _hidden(row: ChartRow, chart: Chart, day: date) -> list[str]:
    """The cells whose count the chart does not show."""
    shown = {
        group["name"]
        for group in chart.get("groups", ())
        if "size" in group or _count(group)["at_least"] is not None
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
    # Neither counts every match, and the upset rate leaves out even ones.
    if PREDICTED & {one[0], other[0]}:
        return False
    (low, high), (other_low, other_high) = (
        _total(key, release.charts[key]) for key in (one, other)
    )
    return max(low, other_low) == min(high, other_high)


def prediction_pair(history: Sequence[Release], one: Key, other: Key) -> bool:
    """ADR 0164's accepted pair, for these two charts in one release and
    nothing else: a group of upsets is two live groups added together."""
    pair = {"live_predictions", "upset_rate"}
    return len(history) == 1 and {one[0], other[0]} == pair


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
    adds. The case of the two prediction charts excuses only what the second
    one adds in one release, never what a chart gives away on its own. Returns
    how many it checked, and how many each accepted case excused.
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
            elif witnesses and prediction_pair(history, key, second):
                result["prediction pair"] += 1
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


def _delete_matches(played: Sequence[Match]) -> None:
    models.QuerySet(Game).filter(match__in=played).delete()
    models.QuerySet(Match).filter(pk__in=[match.pk for match in played]).delete()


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
        partial(_delete_matches, played),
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


PREDICTION_CHART_KEYS: Final = {
    *("status", "released_on", "methods_version", "demonstration", "progress"),
    *("engine_version", "parameters_version", "matches", "method", "groups"),
}


def read_answer(
    viewer: "User", operation: str = "get_community_insights"
) -> dict[str, Any]:
    client = Client()
    client.force_login(viewer)
    response = client.get(reverse(f"api-v1:{operation}"))
    assert response.status_code == 200, response.content
    answer: dict[str, Any] = response.json()
    return answer


def read_predictions(viewer: "User") -> dict[str, Any]:
    """OPEN's own charts, without the fixed table beside them."""
    answer = read_answer(viewer, "get_prediction_results")
    return {name: chart for name, chart in answer.items() if name in PREDICTED}


def read_both(viewer: "User") -> dict[str, Any]:
    return {**read_answer(viewer), **read_predictions(viewer)}


def check_predictions_answer(answer: dict[str, Any]) -> None:
    """CS22, as ``check_answer``. The versions are part of this answer, and
    only of a published chart (CS17)."""
    assert set(answer) == PREDICTED, "a prediction chart is missing"
    stored = {
        chart["chart"]: (release, chart)
        for release in CommunityRelease.objects.all()
        for chart in release.charts
    }
    for name, chart in answer.items():
        if name not in stored:
            assert chart is None, f"{name}: a chart that is not released"
            continue
        release, published = stored[name]
        assert set(chart) == PREDICTION_CHART_KEYS, f"{name}: an unknown key"
        shows = published["status"] == "published"
        version = published["version"] if shows else {}
        expected = {
            "status": published["status"],
            "released_on": release.released_on.isoformat(),
            "methods_version": release.methods_version,
            "demonstration": published["demonstration"],
            "progress": published.get("progress"),
            "engine_version": version.get("engine_version"),
            "parameters_version": version.get("parameters_version"),
            "matches": published.get("matches"),
            # Fixed text: the same for every release.
            "method": list(community.PREDICTION_METHODS[name]),
            "groups": [
                {
                    "chance_from": CHANCES.index(group["name"]) / 10,
                    "chance_to": (CHANCES.index(group["name"]) + 1) / 10,
                    "predicted_chance": _fraction(group["mean_chance"]),
                    "win_rate": _fraction(group["percentage"]),
                    "matches": group["matches"],
                }
                for group in published.get("groups", ())
            ],
        }
        for key, value in expected.items():
            assert chart[key] == value, f"{name}: {key} is not as published"


def _fraction(percent: int | None) -> float | None:
    return None if percent is None else percent / 100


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
        yield "no player", read_both(community.viewer)
        yield "under 18", read_both(minor.account)
        for viewer, values in settings_of_player.items():
            set_privacy(player, **values)
            yield viewer, read_both(player.account)

    with undone():
        change(minor, birth_year=UNDER_18)
        publish(FIRST_RELEASE, fresh=True)
        first = read_both(community.viewer)
        assert first["charts"], "nothing was released"
        assert all(first[name] for name in PREDICTED), "nothing was released"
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
        before = read_both(community.viewer)
        assert before["charts"], "nothing was released"
        assert all(before[name] for name in PREDICTED), "nothing was released"
        set_privacy(community.batch, ranking_visibility=SHOWN)
        change(community.batch_matches, status=MatchStatus.CONFIRMED)
        publish(SAME_PERIOD)
        assert read_both(community.viewer) == before, "the answer changed in a period"


# Send these to every operation: some need them, and the others ignore them.
QUERY: Final = {
    "year": "2026",
    "month": "6",
    "format": "doubles",
    "rating_format": "doubles",
}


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
