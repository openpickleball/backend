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
"""

import random
from collections.abc import Callable, Collection, Iterator, Sequence
from itertools import product

from apps.insights.disclosure import (
    US_STATES,
    AgePlayer,
    PublishedChart,
    StatePlayer,
    WithheldChart,
    players_by_state,
    rating_spread,
    ratings_by_age,
)

SEED = 721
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
