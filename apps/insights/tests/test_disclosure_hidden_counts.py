"""No hidden count can be worked out from one published player chart (#721).

A hidden count is a state that a chart leaves out, or a band inside a merged
group. It cannot be worked out when other players, with a different count
there, give exactly the same chart. So these tests look for such players:
for every hidden count in every small case, and in many random ones from a
fixed seed. Made-up counts only.

CS15 is not caught this way. A chart shows size ranges and no total (CS13,
CS18), so even one hidden state cannot be worked out. CS15 is checked
directly instead, here for every case and in ``test_disclosure.py``.
``test_the_search_finds_a_leak`` shows that the search can fail.

The searches of merged bands are weak evidence. They do not catch a chart
that shows exact counts or statistics that are not rounded, or one that
shows with two groups (CS16). The direct tests in ``test_disclosure.py`` do.

The last tests compare two releases with one player more or fewer in the
second (#728), and look at every count that either of them hides.
``test_community_privacy.py`` does that for real releases, and for every pair
of charts.
"""

import random
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import asdict, dataclass
from functools import cache
from itertools import combinations, product
from types import SimpleNamespace
from typing import Any

import pytest

from apps.insights.disclosure import (
    US_STATES,
    AgePlayer,
    Disclosure,
    DivisionPlayer,
    PublishedChart,
    StatePlayer,
    WithheldChart,
    players_by_state,
    rating_spread,
    ratings_by_age,
    ratings_by_division,
)
from apps.insights.schemas import SERVED_CHARTS
from apps.insights.tests.community_privacy import (
    FIRST_RELEASE,
    Release,
    regrouped,
    released,
)

SEED = 721
CASES = 200
# The chart whose two-release question #734 must settle before its release.
UNDECIDED_CHART = "players_by_state"
RELEASE_YEAR = 2026
# A state the chart never shows here, so there is always an empty one.
EMPTY_STATE = "Wyoming"
STATES = ("Florida", "Ohio", "Texas", "Utah", "Vermont")
RATING_BANDS = [2.0 + 0.5 * band for band in range(12)]
# The lowest age of each band.
AGE_BANDS = {
    "18 to 29": 18,
    "30 to 39": 30,
    "40 to 49": 40,
    "50 to 59": 50,
    "60 to 69": 60,
    "70 and over": 70,
}

Counts = dict[str, int]
Chart = PublishedChart | WithheldChart


def other_cases(counts: Counts, hidden: str) -> Iterator[Counts]:
    """Cases with one more or one fewer in ``hidden``: alone, then against
    one other group (so the total stays), then with every group of the same
    size or a little more raised, so that ``hidden`` stays the smallest."""
    for step in (1, -1):
        count = counts[hidden] + step
        if count < 0:
            continue
        changed = counts | {hidden: count}
        yield changed
        for other, size in counts.items():
            if other != hidden and size >= step:
                yield changed | {other: size - step}
        yield changed | {
            other: max(size, count + 1)
            for other, size in counts.items()
            if other != hidden and size >= counts[hidden]
        }


def can_be_worked_out(
    counts: Counts, hidden: str, publish: Callable[[Counts], object]
) -> bool:
    """Whether the search finds no other count for ``hidden`` that gives the
    same chart."""
    chart = publish(counts)
    return all(publish(other) != chart for other in other_cases(counts, hidden))


def state_chart(counts: Counts, previous: Collection[str] = ()) -> Chart:
    players: list[StatePlayer] = []
    for state, count in counts.items():
        player = StatePlayer(
            state=state,
            shows_region=True,
            shows_in_area_rankings=True,
            adult_on_release_day=True,
        )
        players += [player] * count
    return players_by_state(players, rating_format="doubles", previous=previous).chart


def spread_chart(counts: Counts) -> Chart:
    ratings = [
        float(band.split()[0]) for band, count in counts.items() for _ in range(count)
    ]
    return rating_spread(ratings, rating_format="doubles", version=None).chart


def shown_in(chart: Chart) -> set[str]:
    return (
        {group.name for group in chart.groups}
        if isinstance(chart, PublishedChart)
        else set()
    )


def check_states(counts: Counts, previous: Collection[str]) -> int:
    """Check every hidden count; return how many there were in a chart that
    shows."""

    def publish(changed: Counts) -> Chart:
        return state_chart(changed, previous)

    chart = publish(counts)
    if isinstance(chart, WithheldChart):
        return 0
    hidden = [state for state in counts if state not in shown_in(chart)]
    # CS15: with a state too small, one that is large enough is hidden too,
    # and no state that shows is smaller.
    large = [s for s, n in counts.items() if n >= (20 if s in previous else 25)]
    held_back = [state for state in hidden if state in large]
    assert len(held_back) == 1
    assert counts[held_back[0]] == min(counts[state] for state in large)
    for state in hidden:
        assert not can_be_worked_out(counts, state, publish), (counts, previous, state)
    return len(hidden)


def test_no_hidden_state_can_be_worked_out_in_any_small_case() -> None:
    checked = 0
    for sizes in product((0, 19, 20, 24, 25, 50), repeat=len(STATES)):
        # The order of the states matters only for a tie.
        if list(sizes) != sorted(sizes):
            continue
        counts = dict(zip(STATES, sizes, strict=True)) | {EMPTY_STATE: 0}
        checked += check_states(counts, ())
        checked += check_states(counts, STATES)

    assert checked > 100


def test_no_hidden_state_can_be_worked_out_in_random_cases() -> None:
    chance = random.Random(SEED)  # noqa: S311 - test data, not a secret
    checked = 0
    for _ in range(150):
        states = chance.sample(US_STATES, 8)
        counts = {
            state: chance.choice((0, 5, 19, 22, 25, 49, 60, 99)) for state in states
        }
        counts[states[0]] = chance.randrange(20)
        previous = chance.sample(states[1:], 3)
        checked += check_states(counts, previous)

    assert checked > 100


def test_no_band_in_a_merged_rating_group_can_be_worked_out() -> None:
    names = [f"{low:.1f} to {low + 0.5:.1f}" for low in RATING_BANDS]
    chance = random.Random(SEED)  # noqa: S311 - test data, not a secret
    cases: list[Sequence[int]] = [
        (*low, 20, 20, 20, *high)
        for low in product((0, 1, 9, 10), repeat=4)
        for high in ((0, 0, 0, 0, 0), (0, 9, 0, 0, 0), (10, 0, 0, 0, 1))
    ]
    cases += [
        [chance.choice((0, 0, 1, 4, 9, 10, 11, 30)) for _ in names] for _ in range(300)
    ]
    checked = 0
    for sizes in cases:
        counts = dict(zip(names, sizes, strict=True))
        chart = spread_chart(counts)
        if isinstance(chart, WithheldChart):
            continue
        for band in set(names) - shown_in(chart):
            assert not can_be_worked_out(counts, band, spread_chart), (counts, band)
            checked += 1

    assert checked > 1000


def age_player(age: int, rating: float) -> AgePlayer:
    return AgePlayer(birth_year=RELEASE_YEAR - age - 1, rating=rating, shows_age=True)


def test_no_band_in_a_merged_age_group_can_be_worked_out() -> None:
    """Move one player to another band, with the same rating."""
    chance = random.Random(SEED)  # noqa: S311 - test data, not a secret
    # The last release's groups, by the two limits.
    earlier = ((), tuple(AGE_BANDS), ("18 to 39", "60 and over", "50 and over"))
    checked = 0
    for number in range(300):
        previous = earlier[number % 3]
        people = [
            (band, round(chance.uniform(2.0, 8.0), 3))
            for band in AGE_BANDS
            for _ in range(chance.choice((0, 3, 12, 20, 24, 25, 40, 60)))
        ]

        def publish(
            people: list[tuple[str, float]], previous: Collection[str] = previous
        ) -> Chart:
            return ratings_by_age(
                [age_player(AGE_BANDS[band], rating) for band, rating in people],
                rating_format="doubles",
                release_year=RELEASE_YEAR,
                previous=previous,
            ).chart

        chart = publish(people)
        if isinstance(chart, WithheldChart):
            continue
        for hidden in set(AGE_BANDS) - shown_in(chart):
            moves = (
                [*people[:index], (to, rating), *people[index + 1 :]]
                for index, (band, rating) in enumerate(people)
                for to in AGE_BANDS
                if (band == hidden) != (to == hidden)
            )
            assert any(publish(moved) == chart for moved in moves), (previous, hidden)
            checked += 1

    assert checked > 100


def test_the_search_finds_a_leak() -> None:
    """With exact counts, a total, and one hidden state, the search fails."""

    def unsafe(counts: Counts) -> object:
        shown = {state: count for state, count in counts.items() if count >= 25}
        return shown, sum(counts.values())

    counts = {"Florida": 30, "Ohio": 30, "Texas": 30, "Utah": 7}
    assert can_be_worked_out(counts, "Utah", unsafe)
    # A second hidden state is what CS15 adds: the total is then no help.
    assert not can_be_worked_out(counts | {"Iowa": 9}, "Utah", unsafe)


# Two releases, with one player more or fewer in the second

type Sizes = tuple[int, ...]
type Previous = tuple[str, ...]
# The published chart of groups of these sizes, after a release that had these
# groups large enough.
type Publish = Callable[[Sizes, Previous], Disclosure]


@dataclass(frozen=True)
class TwoReleases:
    names: tuple[str, ...]
    sizes: tuple[Sizes, Sizes]
    previous: tuple[Previous, Previous]
    charts: tuple[Chart, Chart]


# Whether ADR 0153 accepts that the count of a group (by its number), hidden
# in the first (0) or the second (1) release, follows from the two.
type Accepts = Callable[[TwoReleases, int, int], bool]


def one_player_more_or_fewer(sizes: Sizes) -> Iterator[Sizes]:
    for index, size in enumerate(sizes):
        for step in (1, -1):
            if size + step >= 0:
                yield (*sizes[:index], size + step, *sizes[index + 1 :])


def similar(sizes: Sizes, hidden: int) -> Iterator[Sizes]:
    """``sizes``, then sizes with another count at ``hidden``: alone, with one
    other group changed, and with two groups swapped. Last, with ``hidden``
    and one other near a limit of 20 or 25, and the rest a little larger, so
    that another group can be the smallest."""
    yield sizes
    steps = (1, -1, 2, -2, 3, -3)
    others = [index for index in range(len(sizes)) if index != hidden]
    for step in steps:
        changed = {hidden: sizes[hidden] + step}
        yield _with(sizes, changed)
        for other, other_step in product(others, steps):
            yield _with(sizes, changed | {other: sizes[other] + other_step})
    for one, other in combinations(range(len(sizes)), 2):
        yield _with(sizes, {one: sizes[other], other: sizes[one]})
    near = (19, 20, 21, 22, 24, 25, 26, 27)
    for limit, more in product((20, 25), (0, 1, 2)):
        larger = {index: n + more for index, n in enumerate(sizes) if n >= limit}
        for other, size, other_size in product(others, near, near):
            yield _with(sizes, larger | {hidden: size, other: other_size})


def _with(sizes: Sizes, changed: dict[int, int]) -> Sizes:
    return tuple(changed.get(index, size) for index, size in enumerate(sizes))


def follows_from_two(
    pair: TwoReleases, release: int, hidden: int, publish: Publish
) -> bool:
    """Whether the search finds no other count for ``hidden`` in ``release``
    that gives the same two charts, whoever joined or left between them."""
    for before in similar(pair.sizes[0], hidden):
        if min(before) < 0:
            continue
        first = publish(before, pair.previous[0])
        if first.chart != pair.charts[0]:
            continue
        for after in one_player_more_or_fewer(before):
            if (before, after)[release][hidden] != pair.sizes[release][hidden] and (
                publish(after, first.large_enough).chart == pair.charts[1]
            ):
                return False
    return True


def check_two_releases(
    publish: Publish, names: tuple[str, ...], sizes: Sizes, accepts: Accepts
) -> int:
    """Look at every count hidden in either release, in cases from a fixed
    seed. Returns how many followed and are accepted."""
    chance = random.Random(SEED)  # noqa: S311 - test data, not a secret
    checked = accepted = 0
    for number in range(CASES):
        before = tuple(0 if n in EMPTY else chance.choice(sizes) for n in names)
        after = chance.choice(list(one_player_more_or_fewer(before)))
        previous = names if number % 2 else ()
        first = publish(before, previous)
        second = publish(after, first.large_enough)
        pair = TwoReleases(
            names,
            (before, after),
            (previous, first.large_enough),
            (first.chart, second.chart),
        )
        for release, hidden in product((0, 1), range(len(names))):
            if names[hidden] in shown_in(pair.charts[release]):
                continue
            checked += 1
            if follows_from_two(pair, release, hidden, publish):
                assert accepts(pair, release, hidden), (pair, release, names[hidden])
                accepted += 1
    assert checked > 100
    return accepted


def never(pair: TwoReleases, release: int, hidden: int) -> bool:
    return False


def in_a_regrouped_band(pair: TwoReleases, release: int, hidden: int) -> bool:
    key = (str(pair.charts[0].chart), "doubles")
    history = [
        Release(FIRST_RELEASE, {key: asdict(chart)}, {key: Counter()})
        for chart in pair.charts
    ]
    return regrouped(history, key, pair.names[hidden])


def at_its_own_limit(pair: TwoReleases, release: int, hidden: int) -> bool:
    """The division chart appeared or disappeared because this group did, so
    its count was just under the limit it needed (CS12)."""
    limit = 20 if pair.names[hidden] in pair.previous[release] else 25
    other_release = pair.sizes[1 - release][hidden]
    return (
        bool(shown_in(pair.charts[1 - release]))
        and pair.sizes[release][hidden] == limit - 1
        and other_release == limit
    )


@cache
def _states(sizes: Sizes, previous: Previous) -> Disclosure:
    return players_by_state(
        [
            StatePlayer(
                state=state,
                shows_region=True,
                shows_in_area_rankings=True,
                adult_on_release_day=True,
            )
            for state, size in zip(TWO_RELEASE_STATES, sizes, strict=True)
            for _ in range(size)
        ],
        rating_format="doubles",
        previous=previous,
    )


@cache
def _spread(sizes: Sizes, previous: Previous) -> Disclosure:
    ratings = [
        low for low, n in zip(RATING_BANDS, sizes, strict=True) for _ in range(n)
    ]
    return rating_spread(ratings, rating_format="doubles", version=None)


# Every player has the same rating in the next two, so only the groups and
# their sizes can tell.


@cache
def _ages(sizes: Sizes, previous: Previous) -> Disclosure:
    return ratings_by_age(
        [
            player
            for age, size in zip(AGE_BANDS.values(), sizes, strict=True)
            for player in [age_player(age, 3.0)] * size
        ],
        rating_format="doubles",
        release_year=RELEASE_YEAR,
        previous=previous,
    )


@cache
def _divisions(sizes: Sizes, previous: Previous) -> Disclosure:
    return ratings_by_division(
        [
            DivisionPlayer(
                division=division,
                rating=3.0,
                shows_division=True,
                adult_on_release_day=True,
            )
            for division, size in zip(DIVISIONS, sizes, strict=True)
            for _ in range(size)
        ],
        rating_format="doubles",
        previous=previous,
    )


# States that are empty in every case. The reader does not know that, so the
# search may fill one. The first and the last, for CS15's order.
EMPTY = ("Alabama", EMPTY_STATE)
TWO_RELEASE_STATES = ("Alabama", *STATES, "Virginia", "Washington", EMPTY_STATE)
RATING_NAMES = tuple(f"{low:.1f} to {low + 0.5:.1f}" for low in RATING_BANDS)
DIVISIONS = ("mens", "womens")
STATE_SIZES = (0, 5, 19, 20, 21, 24, 25, 26, 40, 70)


@pytest.mark.parametrize(
    ("publish", "names", "sizes", "accepts"),
    [
        (
            _spread,
            RATING_NAMES,
            (0, 0, 1, 4, 9, 10, 11, 19, 20, 30),
            in_a_regrouped_band,
        ),
        (
            _ages,
            tuple(AGE_BANDS),
            (0, 0, 1, 5, 19, 20, 24, 25, 26, 40, 49, 50),
            in_a_regrouped_band,
        ),
        (
            _divisions,
            DIVISIONS,
            (0, 5, 18, 19, 20, 21, 24, 25, 26, 49, 50, 99),
            at_its_own_limit,
        ),
    ],
    ids=["spread", "age", "division"],
)
def test_only_an_accepted_count_follows_from_two_releases(
    publish: Publish, names: tuple[str, ...], sizes: Sizes, accepts: Accepts
) -> None:
    """ADR 0153, "Two releases compared". The accepted case must occur here,
    or the exception would not be needed."""
    assert check_two_releases(publish, names, sizes, accepts) > 0


def test_no_hidden_state_follows_from_two_releases() -> None:
    """At the sizes that #734 need not settle."""
    check_two_releases(_states, TWO_RELEASE_STATES, STATE_SIZES, never)


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason=f"{UNDECIDED_CHART}: undecided in #734"
)
def test_no_hidden_state_follows_from_two_releases_at_any_size() -> None:
    check_two_releases(_states, TWO_RELEASE_STATES, (0, 19, 49, 50, 70), never)


@pytest.mark.django_db
def test_the_undecided_chart_is_not_released() -> None:
    """Remove this with the xfail above, when #734 has settled the rule."""
    stored = {chart for chart, _ in released(FIRST_RELEASE, fresh=True).charts}

    assert UNDECIDED_CHART not in {*stored, *SERVED_CHARTS}, (
        f"{UNDECIDED_CHART} can give away a hidden count over two releases. "
        "Settle that in #734 before it is released."
    )


def test_the_two_release_search_finds_a_leak() -> None:
    """With every exact count but the hidden one, and the total, it fails."""

    def unsafe(sizes: Sizes, previous: Previous) -> Any:
        shown = tuple(size if size >= 25 else None for size in sizes)
        return SimpleNamespace(chart=(shown, sum(sizes)), large_enough=())

    def follows(before: Sizes, after: Sizes) -> bool:
        charts = (unsafe(before, ()).chart, unsafe(after, ()).chart)
        pair = TwoReleases((), (before, after), ((), ()), charts)
        return follows_from_two(pair, 0, 3, unsafe)

    assert follows((30, 30, 30, 7), (31, 30, 30, 7))
    assert not follows((30, 30, 30, 7, 9), (31, 30, 30, 7, 9))
