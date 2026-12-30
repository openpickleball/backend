"""Compare ways to tell a player that they improved, on made-up players (#740).

It makes up pools of players whose true skill is known, lets them play for
two years, and asks which measure finds the players who really got better in
the second year without naming the ones who did not. Run it from the
repository root with:

    uv run python -m scripts.compare_improvement_measures \
        --output docs/insights/05-improvement-results.md --workers 8

Add `--seeds 2` for a quick look. The same command always writes the same
bytes, whatever the number of workers. It needs no database and no settings.

Every rating, expected share of points, and reliability comes from the
installed engine. All the players are made up.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import multiprocessing
import random
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import cached_property
from pathlib import Path
from statistics import StatisticsError, correlation, fmean, stdev

import open_engine
from open_engine import (
    Config,
    Match,
    MatchType,
    MatchUpdate,
    PlayerSummary,
    RatingEngine,
    RatingFormat,
    ScoringType,
    expected_point_share,
    replay,
    replay_with_updates,
)

# Every number below that is in rating points is in the units of this set. In v2
# they are 2.28 times those of v1, the set of the first run. Take them with you
# when the set changes, and nothing else, so that the players stay the same. The
# ends of the scale do not follow: 0.0 to 8.0 in v2 is about 2.2 to 5.7 in v1
# units, so a few more players have a true skill outside what the engine can rate.
CONFIG = Config.published("v2")
SCALE = CONFIG.scale_by_scoring[ScoringType.SIDE_OUT]

START = date(2025, 1, 6)
WEEKS = 104
WINDOW_WEEK = 52
MIDDLE_WEEK = 78
WINDOW_START = START + timedelta(weeks=WINDOW_WEEK)
MIDDLE = START + timedelta(weeks=MIDDLE_WEEK)
END = START + timedelta(weeks=WEEKS)

PLAYERS = 240
CLEAR, LARGE = 0.57, 1.14  # the two sizes of a true change
CHANGES = {LARGE: 0.2, CLEAR: 0.1, 0.0: 0.4, -CLEAR: 0.1, -LARGE: 0.2}
START_MEAN = 3.0  # where every rating starts
START_SD = 1.14
START_ENDS = (0.492, 5.964)  # of the players who were there from the start
LATER_START = (0.72, 5.28)  # of those who join later, all as likely
RATES = (12, 26, 52, 104)  # matches a year
JOIN_WEEKS = {0: 0.6, 39: 0.2, WINDOW_WEEK: 0.2}
RISING_JOIN_WEEK = 78  # replaces the last join week in the rising pool
PAIRED_SHARE = 0.24  # of the doubles players, in regular pairs
ROUNDS = 2  # a week
PAIRING_SD = 0.684
FORM_SD = 0.456
RANDOM_PAIRING_SD = 2280.0  # so large that skill does not matter
MAIN_CASE = (FORM_SD, PAIRING_SD)
OTHER_CASES = {
    "form SD 0.0": (0.0, PAIRING_SD),
    "form SD 0.912": (0.912, PAIRING_SD),
    "random pairing": (FORM_SD, RANDOM_PAIRING_SD),
}
LIFT = 1.14  # what the whole pool gains in the lifted and rising pools
WEAKER = "weaker newcomers"
NEWCOMER_DROP = 1.596  # how much lower later joiners start in that pool
SHIFTED_POOLS = ("lifted", "rising", WEAKER)

CALIBRATION_SEEDS = range(40)
TEST_SEEDS = range(100, 140)

MIN_MATCHES = 10
MIN_HALF_MATCHES = 5
MIN_SAME_OPPONENTS = 3
BANDS = (10, 20, 40, 80)  # the fewest matches in the window of each band
FAR_START = 1.596  # from the engine's starting rating
STRICT, LOOSE = 95, 80  # percentiles of the level players' values

MEASURES = (
    "since_start",
    "year_change",
    "standing",
    "beat_expected",
    "same_opponents",
    "two_halves",
)
JUDGED = [
    (measure, audience)
    for measure in MEASURES
    for audience in ("everyone", "established")
    if (measure, audience)
    != ("standing", "everyone")  # only established players have one
]
FORMATS = (RatingFormat.SINGLES, RatingFormat.DOUBLES)

type Team = tuple[str, ...]
type Case = tuple[float, float]  # the form SD and the pairing SD
type Rule = Callable[["Row"], bool]


@dataclass(frozen=True)
class World:
    """One pool of players over two years."""

    seed: int
    rating_format: RatingFormat
    pool: str = "mixed"  # or one of SHIFTED_POOLS
    form_sd: float = FORM_SD
    pairing_sd: float = PAIRING_SD
    players: int = PLAYERS

    def draws(self, kind: str) -> random.Random:
        """A generator for one kind of draw, the same in every pool with this seed."""
        text = f"740-{self.seed}-{self.rating_format.value}-{kind}"
        return random.Random(text)  # noqa: S311 - a repeatable simulation, not a secret


@dataclass(frozen=True)
class Person:
    """A made-up player and the truth about them."""

    id: str
    start: float
    change: float
    rate: int
    join: int
    partner: str | None


@dataclass(frozen=True)
class Played:
    """One match from one player's side."""

    day: date
    share: float
    expected: float
    opponents: Team


@dataclass(frozen=True)
class Row:
    """What each measure says about one player, beside the truth."""

    seed: int
    person: Person
    matches: int  # in the window
    established: bool  # at the start of the window and at the end
    values: dict[str, float | None]
    partner_change: float | None


@dataclass(frozen=True)
class Season:
    """The outcome of one world."""

    rows: list[Row]
    digest: str  # of every match


# The made-up seasons


def make_people(world: World) -> list[Person]:
    """The players of a world. Regular pairs come first."""
    draws = {kind: world.draws(kind) for kind in ("rate", "join", "start", "change")}
    doubles = world.rating_format is RatingFormat.DOUBLES
    pairs = round(world.players * PAIRED_SHARE / 2) if doubles else 0
    people: list[Person] = []
    for size in [2] * pairs + [1] * (world.players - 2 * pairs):
        rate = draws["rate"].choice(RATES)
        join = _pick(draws["join"], JOIN_WEEKS)
        ids = [f"P{len(people) + at:03d}" for at in range(size)]
        for player in ids:
            if join == 0:
                start = draws["start"].gauss(START_MEAN, START_SD)
                start = min(max(start, START_ENDS[0]), START_ENDS[1])
            else:
                start = draws["start"].uniform(*LATER_START)
            change = _pick(draws["change"], CHANGES)
            partner = next((other for other in ids if other != player), None)
            people.append(Person(player, start, change, rate, join, partner))
    if world.pool == WEAKER:
        return [
            person
            if person.join == 0
            else replace(person, start=person.start - NEWCOMER_DROP)
            for person in people
        ]
    if world.pool == "rising":
        return [
            replace(person, join=RISING_JOIN_WEEK)
            if person.join == WINDOW_WEEK
            else person
            for person in people
        ]
    return people


def _pick[T](rng: random.Random, chances: Mapping[T, float]) -> T:
    return rng.choices(list(chances), list(chances.values()))[0]


def progress(week: int) -> float:
    """How much of the window has passed, from 0 to 1."""
    return min(max((week - WINDOW_WEEK) / (WEEKS - WINDOW_WEEK), 0.0), 1.0)


def true_skill(person: Person, week: int, pool: str) -> float:
    skill = person.start + person.change * progress(week)
    if pool == "lifted":
        skill += LIFT * progress(week)
    if pool == "rising":
        skill += LIFT * max(progress(week) - progress(person.join), 0.0)
    return skill


def play(world: World, people: Sequence[Person]) -> list[Match]:
    """Two years of matches, one game each."""
    attend, pairing, form, points = (
        world.draws(kind) for kind in ("attend", "pairing", "form", "points")
    )
    matches: list[Match] = []
    for week in range(WEEKS):
        skill = {person.id: true_skill(person, week, world.pool) for person in people}
        coming: list[list[Team]] = [[] for _ in range(ROUNDS)]
        for person in people:
            if person.partner is not None and person.partner < person.id:
                continue  # comes with their partner
            # Drawn before they join too, so that every pool shares the draws.
            times = person.rate // 52 + (attend.random() < person.rate % 52 / 52)
            rounds = attend.sample(range(ROUNDS), times)
            if week >= person.join:
                unit = (
                    (person.id,)
                    if person.partner is None
                    else (person.id, person.partner)
                )
                for number in rounds:
                    coming[number].append(unit)
        for number, units in enumerate(coming):
            keys = {
                player: level + pairing.gauss(0, world.pairing_sd)
                for player, level in skill.items()
            }
            day = START + timedelta(weeks=week, days=number)
            for team_a, team_b in pair_up(units, keys, world.rating_format.team_size):
                share = expected_point_share(
                    fmean(skill[player] for player in team_a)
                    + form.gauss(0, world.form_sd),
                    fmean(skill[player] for player in team_b),
                    SCALE,
                )
                matches.append(
                    Match(
                        match_id=f"M{len(matches):05d}",
                        team_a=team_a,
                        team_b=team_b,
                        games=(_game(points, share),),
                        played_on=day,
                        rating_format=world.rating_format,
                        match_type=MatchType.LEAGUE,
                    )
                )
    return matches


def pair_up(
    units: Iterable[Team], keys: Mapping[str, float], team_size: int
) -> list[tuple[Team, Team]]:
    """The matches of a round: neighbours in the order of the keys. Leftovers sit out."""

    def key(team: Team) -> float:
        return fmean(keys[player] for player in team)

    teams = [unit for unit in units if len(unit) == team_size]
    if team_size == 2:
        solo = sorted((unit for unit in units if len(unit) == 1), key=key)
        teams += [one + other for one, other in _neighbours(solo)]
    return _neighbours(sorted(teams, key=key))


def _neighbours(teams: Sequence[Team]) -> list[tuple[Team, Team]]:
    return list(zip(teams[::2], teams[1::2], strict=False))


def _game(points: random.Random, share: float) -> tuple[int, int]:
    """One game to 11, win by 2, each point won with the share."""
    a = b = 0
    while max(a, b) < 11 or abs(a - b) < 2:
        if points.random() < share:
            a += 1
        else:
            b += 1
    return a, b


# The measures


def measure(
    world: World, people: Sequence[Person], matches: Sequence[Match]
) -> list[Row]:
    """Every measure for every player."""
    run = replay_with_updates(matches, cfg=CONFIG, as_of=END)
    window = [match for match in matches if match.played_on >= WINDOW_START]
    halves = [
        [match for match in window if match.played_on < MIDDLE],
        [match for match in window if match.played_on >= MIDDLE],
    ]
    earlier = [match for match in matches if match.played_on < WINDOW_START]
    now = _summaries(run.engine, world, END)
    before = _summaries(
        replay(earlier, cfg=CONFIG, as_of=WINDOW_START), world, WINDOW_START
    )
    first, second = (
        _summaries(replay(half, cfg=CONFIG, as_of=END), world, END) for half in halves
    )
    played, first_rating = _from_each_side(run.updates)
    established = {
        player
        for player, summary in now.items()
        if summary.established and player in before and before[player].established
    }
    rank_now, rank_before = (
        percentiles({player: ratings[player].rating for player in sorted(established)})
        for ratings in (now, before)
    )
    change = {person.id: person.change for person in people}

    rows = []
    for person in people:
        player = person.id
        games = [game for game in played[player] if game.day >= WINDOW_START]
        values: dict[str, float | None] = dict.fromkeys(MEASURES)
        if len(games) >= MIN_MATCHES:
            rating = now[player].rating
            old = before[player].rating if player in before else CONFIG.default_rating
            values["since_start"] = rating - first_rating[player]
            values["year_change"] = rating - old
            if player in established:
                values["standing"] = rank_now[player] - rank_before[player]
            values["beat_expected"] = beat_expected(games)
            values["same_opponents"] = same_opponents(games)
            if all(
                player in half and half[player].matches_played >= MIN_HALF_MATCHES
                for half in (first, second)
            ):
                values["two_halves"] = second[player].rating - first[player].rating
        partner_change = None if person.partner is None else change[person.partner]
        rows.append(
            Row(
                world.seed,
                person,
                len(games),
                player in established,
                values,
                partner_change,
            )
        )
    return rows


def _summaries(
    engine: RatingEngine, world: World, day: date
) -> dict[str, PlayerSummary]:
    return {
        player: engine.player_summary(player, world.rating_format, day)
        for player in engine.players
    }


def _from_each_side(
    updates: Iterable[MatchUpdate],
) -> tuple[dict[str, list[Played]], dict[str, float]]:
    """Each player's matches, and their rating before the first one."""
    played: dict[str, list[Played]] = defaultdict(list)
    first_rating: dict[str, float] = {}
    for update in updates:
        sides = (
            (update.team_a, update.team_b, update.actual_a, update.expected_a),
            (update.team_b, update.team_a, 1 - update.actual_a, 1 - update.expected_a),
        )
        for own, other, share, expected in sides:
            opponents = tuple(player.player_id for player in other)
            for player in own:
                first_rating.setdefault(player.player_id, player.rating_before)
                played[player.player_id].append(
                    Played(update.played_on, share, expected, opponents)
                )
    return played, first_rating


def percentiles(ratings: Mapping[str, float]) -> dict[str, float]:
    """The share of the other players rated lower, ties counted half, times 100."""
    others = max(len(ratings) - 1, 1)
    return {
        player: 100
        * (
            sum(other < rating for other in ratings.values())
            + (sum(other == rating for other in ratings.values()) - 1) / 2
        )
        / others
        for player, rating in ratings.items()
    }


def beat_expected(games: Iterable[Played]) -> float:
    """The mean of the share won minus the share the engine expected, times 100."""
    return 100 * fmean(game.share - game.expected for game in games)


def same_opponents(games: Iterable[Played]) -> float | None:
    """How much more of the points a player took from the same opponents, times 100."""
    halves: tuple[dict[str, list[float]], dict[str, list[float]]] = (
        defaultdict(list),
        defaultdict(list),
    )
    for game in games:
        for opponent in game.opponents:
            halves[game.day >= MIDDLE][opponent].append(game.share)
    first, second = halves
    both = [opponent for opponent in first if opponent in second]
    if len(both) < MIN_SAME_OPPONENTS:
        return None
    return 100 * fmean(
        fmean(second[opponent]) - fmean(first[opponent]) for opponent in both
    )


# How a measure is judged


def seen(rows: Iterable[Row], name: str, audience: str) -> list[Row]:
    """The players in the audience who are shown a value."""
    return [
        row
        for row in rows
        if row.values[name] is not None and (audience == "everyone" or row.established)
    ]


def _band(matches: int) -> int:
    return max(band for band in BANDS if band <= matches)


def thresholds(
    rows: Iterable[Row], name: str, audience: str, percent: int
) -> dict[int, float]:
    """For each band of matches, the value that this percent of level players do not pass."""
    level: dict[int, list[float]] = {band: [] for band in BANDS}
    for row in seen(rows, name, audience):
        value = row.values[name]
        if value is not None and row.person.change == 0:
            level[_band(row.matches)].append(value)
    return {
        band: sorted(values)[math.ceil(len(values) * percent / 100) - 1]
        if values
        else math.inf
        for band, values in level.items()
    }


def shows(row: Row, name: str, limits: Mapping[int, float]) -> bool:
    """Whether the player is shown as improving."""
    value = row.values[name]
    return value is not None and value > limits[_band(row.matches)]


def share(rows: Sequence[Row], rule: Rule) -> float | None:
    return sum(map(rule, rows)) / len(rows) if rows else None


def _changed(*changes: float) -> Rule:
    return lambda row: row.person.change in changes


def _both(one: Rule, other: Rule) -> Rule:
    return lambda row: one(row) and other(row)


def _rate(rate: int) -> Rule:
    return lambda row: row.person.rate == rate


LEVEL, WORSE = _changed(0.0), _changed(-CLEAR, -LARGE)
# The kinds of level player that a measure could wrongly praise.
GROUPS: dict[str, Rule] = {
    **{f"{rate} a year": _rate(rate) for rate in RATES},
    "joined a year before": lambda row: row.person.join == 0,
    "joined 3 months before": lambda row: row.person.join == 39,
    "joined at the start": lambda row: row.person.join == WINDOW_WEEK,
    f"started far from {START_MEAN}": lambda row: (
        abs(row.person.start - START_MEAN) > FAR_START
    ),
    f"regular partner at +{LARGE}": lambda row: row.partner_change == LARGE,
}


@dataclass(frozen=True)
class Verdict:
    """How one measure did for one audience, on the test seeds."""

    name: str
    audience: str
    rows: Sequence[Row]  # every player
    strict: Mapping[int, float]
    loose: Mapping[int, float]

    @cached_property
    def seen(self) -> list[Row]:
        return seen(self.rows, self.name, self.audience)

    def shown(
        self, who: Rule, limits: Mapping[int, float] | None = None
    ) -> float | None:
        """The share of these players who are shown as improving."""
        used = self.strict if limits is None else limits
        return share([*filter(who, self.seen)], lambda row: shows(row, self.name, used))

    def standard_error(self) -> float | None:
        """Of the false alarms, from how much they differ between seeds."""
        seeds = sorted({row.seed for row in self.seen})
        each = [self.shown(_both(LEVEL, _seed(seed))) for seed in seeds]
        rates = [rate for rate in each if rate is not None]
        return stdev(rates) / math.sqrt(len(rates)) if len(rates) > 1 else None

    def worst_group(self) -> tuple[float, int, str] | None:
        """The group of level players with the most false alarms, and its size."""
        rates = {
            name: rate
            for name, rule in GROUPS.items()
            if (rate := self.shown(_both(LEVEL, rule))) is not None
        }
        if not rates:
            return None
        name = max(rates, key=rates.__getitem__)
        return rates[name], sum(map(_both(LEVEL, GROUPS[name]), self.seen)), name

    def meets_bar(self) -> bool:
        """The bar, fixed before the first run."""
        level, worse = self.shown(LEVEL), self.shown(WORSE)
        some, much = self.shown(_changed(CLEAR)), self.shown(_changed(LARGE))
        if level is None or worse is None or some is None or much is None:
            return False
        worst = self.worst_group()
        return (
            level <= 0.06
            and (worst is None or worst[0] <= 0.10)
            and worse <= 0.01
            and some >= 0.5
            and much >= 0.8
        )


def _seed(seed: int) -> Rule:
    return lambda row: row.seed == seed


# The results file

type Column = Callable[[Verdict], str]


def _count_column(who: Rule) -> Column:
    """The share shown as improving, and the number of players it is a share of."""
    return lambda one: f"{_percent(one.shown(who))} ({sum(map(who, one.seen))})"


def _by_group(who: Rule) -> dict[str, Column]:
    return {name: _count_column(_both(who, rule)) for name, rule in GROUPS.items()}


def _worst_group(one: Verdict) -> str:
    worst = one.worst_group()
    return "-" if worst is None else f"{_percent(worst[0])} ({worst[1]}, {worst[2]})"


def _group_noise_column(who: Rule) -> Column:
    def cell(one: Verdict) -> str:
        values = _values(filter(who, one.seen), one.name)
        return f"{_number(_spread(values))} ({len(values)})"

    return cell


def _noise_column(change: float) -> Column:
    def cell(one: Verdict) -> str:
        values = _values(filter(_changed(change), one.seen), one.name)
        return f"{_number(_mean(values))} ({_number(_spread(values))})"

    return cell


def _correlation(one: Verdict) -> str:
    truth = [row.person.change for row in one.seen]
    try:
        return _number(correlation(_values(one.seen, one.name), truth))
    except StatisticsError:  # too few values, or all the same
        return "-"


ANY_RISE = dict.fromkeys(BANDS, 0.0)
MAIN: dict[str, Column] = {
    "Shown a value": lambda one: _percent(len(one.seen) / len(one.rows)),
    "False alarms, any rise": lambda one: _percent(one.shown(LEVEL, ANY_RISE)),
    "False alarms, 95% threshold (SE)": lambda one: (
        f"{_percent(one.shown(LEVEL))} ({_percent(one.standard_error())})"
    ),
    "Group with the most false alarms": _worst_group,
    "Got worse, shown as improving": lambda one: _percent(one.shown(WORSE)),
    f"Caught at +{CLEAR}": lambda one: _percent(one.shown(_changed(CLEAR))),
    f"Caught at +{LARGE}": lambda one: _percent(one.shown(_changed(LARGE))),
    f"Caught at +{CLEAR}, 80% threshold": lambda one: _percent(
        one.shown(_changed(CLEAR), one.loose)
    ),
    "Meets the bar": lambda one: "yes" if one.meets_bar() else "no",
}
CAUGHT = {change: _by_group(_changed(change)) for change in (CLEAR, LARGE)}
GROUP_NOISE = {
    name: _group_noise_column(_both(LEVEL, rule)) for name, rule in GROUPS.items()
}
NOISE = {f"{change:+}": _noise_column(change) for change in sorted(CHANGES)}
NOISE["Correlation with the truth"] = _correlation


def report(seasons: Mapping[World, Season], seeds: int, players: int) -> str:
    """The whole results file."""
    known, test = CALIBRATION_SEEDS[:seeds], TEST_SEEDS[:seeds]

    def rows(fmt: RatingFormat, pool: str, case: Case, used: range) -> list[Row]:
        worlds = [World(seed, fmt, pool, *case, players) for seed in used]
        return [row for world in worlds for row in seasons[world].rows]

    def verdicts(fmt: RatingFormat, case: Case) -> list[Verdict]:
        before = rows(fmt, "mixed", case, known)
        after = rows(fmt, "mixed", case, test)
        return [
            Verdict(
                name,
                audience,
                after,
                thresholds(before, name, audience, STRICT),
                thresholds(before, name, audience, LOOSE),
            )
            for name, audience in JUDGED
        ]

    def together(fmt: RatingFormat) -> str:
        mixed, lifted = (
            [
                seasons[World(seed, fmt, pool, *MAIN_CASE, players)].digest
                for seed in test
            ]
            for pool in ("mixed", "lifted")
        )
        same = sum(map(str.__eq__, mixed, lifted))
        early: dict[str, Rule] = {
            "all": lambda row: True,
            "own change 0": LEVEL,
            "established": lambda row: row.established,
        }
        lines = []
        for who, rule in early.items():
            for pool in ("mixed", *SHIFTED_POOLS):
                some = [
                    row
                    for row in rows(fmt, pool, MAIN_CASE, test)
                    if row.person.join == 0 and rule(row)
                ]
                gain = LIFT if pool in ("lifted", "rising") else 0.0
                truth = _mean([row.person.change + gain for row in some])
                means = [truth, *(_mean(_values(some, name)) for name in MEASURES)]
                lines.append([who, pool, *map(_number, means)])
        titles = ["Early players", "Pool", "Mean true change", *MEASURES]
        return (
            "The lifted pool played exactly the same matches as the mixed pool in"
            f" {same} of {len(test)} test seeds.\n\n{_table(titles, lines)}"
        )

    judged = {fmt: verdicts(fmt, MAIN_CASE) for fmt in FORMATS}
    parts = [_header(seeds, players)]
    sections: dict[str, dict[str, Mapping[str, Column]]] = {
        "1. How each measure did": {"": MAIN},
        "2. False alarms by group (number of level players)": {"": _by_group(LEVEL)},
        "3. Improvement caught, by group (number of players)": {
            f", +{change}": columns for change, columns in CAUGHT.items()
        },
        "4. Mean (SD) of the value at each true change": {
            "": NOISE,
            ", SD among level players by group (number of players)": GROUP_NOISE,
        },
    }
    for title, tables in sections.items():
        parts.append(f"## {title}")
        for fmt in FORMATS:
            for name, columns in tables.items():
                parts += [
                    f"### {fmt.value.capitalize()}{name}",
                    _judged(judged[fmt], columns),
                ]
    parts += [
        "## 5. A pool that improves together, or changes",
        f"In the {WEAKER} pool nobody improves on average, but everyone who joins later"
        f" starts {NEWCOMER_DROP} lower. It was added after the first full run.",
    ]
    for fmt in FORMATS:
        parts += [f"### {fmt.value.capitalize()}", together(fmt)]
    parts += [
        "## 6. With other form and pairing, established players",
        "The random pairing case was added after the first full run. In it, partners and"
        " opponents are drawn without regard to skill, but regular pairs stay together.",
    ]
    for name, case in OTHER_CASES.items():
        for fmt in FORMATS:
            some = [v for v in verdicts(fmt, case) if v.audience == "established"]
            parts += [
                f"### {fmt.value.capitalize()}, {name}",
                _judged(some, MAIN),
            ]
    return "\n\n".join(parts) + "\n"


def _header(seeds: int, players: int) -> str:
    return f"""# Improvement measures: results

Generated by `scripts/compare_improvement_measures.py`, do not edit. Every player is made up.

- Engine {open_engine.__version__}, parameter set {CONFIG.params_version}, fingerprint `{CONFIG.parameter_fingerprint()}`.
- {players} players a pool. Form SD {FORM_SD} and pairing SD {PAIRING_SD} unless a table says otherwise.
- Thresholds from {seeds} of {len(CALIBRATION_SEEDS)} calibration seeds (from {CALIBRATION_SEEDS[0]}), results from {seeds} of {len(TEST_SEEDS)} test seeds (from {TEST_SEEDS[0]}).
- "Shown a value" is a share of all players. Every other share is of the players who are shown a value.
- since_start, year_change, and two_halves are in rating points, standing in percentiles, beat_expected and same_opponents in points out of 100.
- The bar, in both formats: at most 5% false alarms (up to 6% allows for sampling error) and at most 10% in every group of table 2, at most 1% of the players who got worse shown as improving, and at least 50% caught at +{CLEAR} and 80% at +{LARGE}.
- "Meets the bar" judges one format at a time. A good enough measure must meet it in both."""


def _judged(verdicts: Iterable[Verdict], columns: Mapping[str, Column]) -> str:
    return _table(
        ["Measure", "Audience", *columns],
        [
            [one.name, one.audience, *(cell(one) for cell in columns.values())]
            for one in verdicts
        ],
    )


def _table(titles: Sequence[str], lines: Iterable[Sequence[str]]) -> str:
    rows = [titles, ["---"] * len(titles), *lines]
    return "\n".join(f"| {' | '.join(cells)} |" for cells in rows)


def _values(rows: Iterable[Row], name: str) -> list[float]:
    return [value for row in rows if (value := row.values[name]) is not None]


def _mean(values: Sequence[float]) -> float | None:
    return fmean(values) if values else None


def _spread(values: Sequence[float]) -> float | None:
    return stdev(values) if len(values) > 1 else None


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:z.3f}"


def run_world(world: World) -> Season:
    people = make_people(world)
    matches = play(world, people)
    digest = hashlib.sha256(repr(matches).encode()).hexdigest()
    return Season(measure(world, people, matches), digest)


def _worlds(seeds: int, players: int) -> list[World]:
    test = TEST_SEEDS[:seeds]
    seasons = [
        ("mixed", case, seed)
        for case in (MAIN_CASE, *OTHER_CASES.values())
        for seed in (*CALIBRATION_SEEDS[:seeds], *test)
    ]
    seasons += [(pool, MAIN_CASE, seed) for pool in SHIFTED_POOLS for seed in test]
    return [
        World(seed, fmt, pool, *case, players)
        for fmt in FORMATS
        for pool, case, seed in seasons
    ]


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Compare ways to measure improvement.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument(
        "--seeds",
        type=int,
        choices=range(1, len(TEST_SEEDS) + 1),
        default=len(TEST_SEEDS),
        metavar="N",
        help="use only the first N calibration and test seeds",
    )
    parser.add_argument("--players", type=int, default=PLAYERS, help="in each pool")
    options = parser.parse_args(arguments)

    began = time.monotonic()
    worlds = _worlds(options.seeds, options.players)
    spawn = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(options.workers, mp_context=spawn) as pool:
        seasons = dict(zip(worlds, pool.map(run_world, worlds), strict=True))
    text = report(seasons, options.seeds, options.players)
    options.output.write_text(text, encoding="utf-8")
    print(f"{len(worlds)} pools in {time.monotonic() - began:.0f} s", file=sys.stderr)


if __name__ == "__main__":
    main()
