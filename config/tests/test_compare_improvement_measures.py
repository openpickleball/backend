"""The comparison of ways to measure improvement (#740).

`scripts/compare_improvement_measures.py` plays made-up seasons and judges
six measures against the true change in skill. These tests use a tiny
world or values written by hand, and never the database.
"""

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path

import open_engine
import pytest
from django.conf import settings
from open_engine import Match, MatchType, RatingFormat

from scripts import compare_improvement_measures as compare
from scripts.compare_improvement_measures import Person, Played, Row, World

SINGLES = RatingFormat.SINGLES
DOUBLES = RatingFormat.DOUBLES
TINY = 24
PERSON = Person("P000", start=3.0, change=0.0, rate=52, join=0, partner=None)


def world(rating_format: RatingFormat = DOUBLES, pool: str = "mixed") -> World:
    return World(1, rating_format, pool, players=TINY)


def played(world: World) -> tuple[list[Person], list[Match]]:
    people = compare.make_people(world)
    return people, compare.play(world, people)


def row(value: float | None, *, change: float = 0.0, matches: int = 10) -> Row:
    values: dict[str, float | None] = dict.fromkeys(compare.MEASURES, value)
    return Row(1, replace(PERSON, change=change), matches, True, values, None)


# The made-up seasons


def test_the_parameter_set_is_the_one_open_uses() -> None:
    assert compare.CONFIG.params_version == settings.OPEN_ENGINE_PARAMETER_SET


def test_a_made_up_pool_starts_where_the_engine_starts() -> None:
    assert compare.CONFIG.default_rating == compare.START_MEAN


def test_the_true_changes_are_as_large_as_the_page_says() -> None:
    """An even player who improves this much wins 64% or 76% of the points."""
    shares = [
        open_engine.expected_point_share(3.0 + change, 3.0, compare.SCALE)
        for change in (compare.CLEAR, compare.LARGE)
    ]

    assert shares == pytest.approx([0.64, 0.76], abs=0.005)


@pytest.mark.parametrize("rating_format", [SINGLES, DOUBLES])
def test_the_same_seed_gives_the_same_matches(rating_format: RatingFormat) -> None:
    _, matches = played(world(rating_format))

    assert matches
    assert played(world(rating_format))[1] == matches
    assert played(replace(world(rating_format), seed=2))[1] != matches


@pytest.mark.parametrize("rating_format", [SINGLES, DOUBLES])
def test_a_pool_that_improves_together_plays_the_same_matches(
    rating_format: RatingFormat,
) -> None:
    assert played(world(rating_format, "lifted"))[1] == played(world(rating_format))[1]


def test_skill_changes_through_the_window() -> None:
    person = replace(PERSON, change=1.14)

    weeks = (0, 52, 78, 104)
    assert [compare.true_skill(person, week, "mixed") for week in weeks] == [
        3.0,
        3.0,
        3.57,
        pytest.approx(4.14),
    ]
    assert [compare.true_skill(person, week, "lifted") for week in weeks] == [
        3.0,
        3.0,
        pytest.approx(4.14),
        pytest.approx(5.28),
    ]


def test_newcomers_to_a_rising_pool_arrive_at_the_old_level() -> None:
    newcomer = replace(PERSON, join=78)

    assert compare.true_skill(PERSON, 78, "rising") == 3.57
    assert compare.true_skill(newcomer, 78, "rising") == 3.0
    assert compare.true_skill(newcomer, 104, "rising") == 3.57


def test_only_a_rising_pool_moves_the_last_join_week() -> None:
    mixed = compare.make_people(world())
    rising = compare.make_people(world(pool="rising"))

    assert {person.join for person in mixed} == {0, 39, 52}
    assert rising == [
        replace(person, join=78) if person.join == 52 else person for person in mixed
    ]


def test_weaker_newcomers_only_start_lower() -> None:
    mixed = compare.make_people(world())
    weaker = compare.make_people(world(pool=compare.WEAKER))

    assert compare.NEWCOMER_DROP == 1.596
    assert weaker == [
        person if person.join == 0 else replace(person, start=person.start - 1.596)
        for person in mixed
    ]


def test_match_counts_follow_the_play_rate() -> None:
    people = [
        replace(PERSON, id=f"P{number:03d}", rate=rate)
        for number, rate in enumerate(rate for rate in compare.RATES for _ in range(10))
    ]
    matches = compare.play(world(SINGLES), people)
    counts = Counter(
        player for match in matches for player in match.team_a + match.team_b
    )

    for rate in compare.RATES:
        mean = sum(counts[person.id] for person in people if person.rate == rate) / 10
        assert mean / 2 == pytest.approx(rate, rel=0.25)


def test_nobody_plays_before_joining_or_twice_a_day() -> None:
    people, matches = played(world())
    joined = {
        person.id: compare.START + timedelta(weeks=person.join) for person in people
    }
    days = [
        (player, match.played_on)
        for match in matches
        for player in match.team_a + match.team_b
    ]

    assert len({joined[player] for player, _ in days}) > 1
    assert all(day >= joined[player] for player, day in days)
    assert len(days) == len(set(days))


def test_regular_pairs_always_partner() -> None:
    people, matches = played(world())
    partner = {person.id: person.partner for person in people if person.partner}
    teams = [team for match in matches for team in (match.team_a, match.team_b)]
    paired = [team for team in teams if partner.keys() & set(team)]

    assert len(partner) == round(TINY * compare.PAIRED_SHARE)
    assert paired
    assert all(partner[first] == second for first, second in paired)


def test_teams_meet_the_nearest_team() -> None:
    keys = {"a": 1.0, "b": 2.0, "c": 5.0, "d": 6.0, "e": 1.4, "f": 1.8, "g": 9.0}
    units = [("d",), ("a",), ("e", "f"), ("c",), ("b",), ("g",)]

    assert compare.pair_up(units, keys, 2) == [(("a", "b"), ("e", "f"))]
    assert compare.pair_up(units[:2], keys, 1) == [(("a",), ("d",))]


def test_random_pairing_ignores_skill() -> None:
    def mean_gap(one: World) -> float:
        people, matches = played(one)
        skill = {person.id: person.start for person in people}
        gaps = [
            abs(skill[match.team_a[0]] - skill[match.team_b[0]]) for match in matches
        ]
        return sum(gaps) / len(gaps)

    near = world(SINGLES)
    far = replace(near, pairing_sd=compare.RANDOM_PAIRING_SD)

    assert mean_gap(far) > 1.5 * mean_gap(near)


# The measures


def test_percentiles_count_ties_as_half() -> None:
    assert compare.percentiles({"a": 3.0, "b": 4.0, "c": 4.0, "d": 5.0, "e": 6.0}) == {
        "a": 0.0,
        "b": 37.5,
        "c": 37.5,
        "d": 75.0,
        "e": 100.0,
    }


def meeting(week: int, opponent: str, share: float, expected: float = 0.5) -> Played:
    return Played(compare.START + timedelta(weeks=week), share, expected, (opponent,))


def test_beat_expected_is_the_mean_surprise_in_points_of_a_hundred() -> None:
    games = [meeting(60, "a", 0.6, 0.5), meeting(61, "b", 0.5, 0.55)]

    assert compare.beat_expected(games) == pytest.approx(2.5)


def test_same_opponents_compares_the_two_halves() -> None:
    games = [
        *(meeting(week, name, 0.4) for week in (52, 77) for name in "abc"),
        meeting(60, "only early", 0.0),
        meeting(78, "a", 0.5),
        meeting(80, "b", 0.6),
        meeting(80, "c", 0.4),
        meeting(80, "c", 0.8),
        meeting(90, "only late", 1.0),
    ]

    assert compare.same_opponents(games) == pytest.approx((10 + 20 + 20) / 3)
    assert (
        compare.same_opponents([game for game in games if game.opponents != ("a",)])
        is None
    )


def one_match(number: int, day: date, score: tuple[int, int]) -> Match:
    return Match(f"m{number}", ("a",), ("b",), (score,), day, SINGLES, MatchType.LEAGUE)


def test_measures_of_two_players_who_only_met_each_other() -> None:
    days = [
        compare.START + timedelta(weeks=week)
        for week in (*range(40, 48), *range(70, 86))
    ]
    matches = [
        one_match(number, day, (11, 5) if day >= compare.WINDOW_START else (5, 11))
        for number, day in enumerate(days)
    ]
    people = [replace(PERSON, id="a"), replace(PERSON, id="b"), replace(PERSON, id="c")]
    a, b, c = compare.measure(world(SINGLES), people, matches)

    assert (a.matches, b.matches, c.matches) == (16, 16, 0)
    for one, other in ((a, b), (b, a)):
        for name in ("since_start", "year_change", "beat_expected"):
            mine, theirs = one.values[name], other.values[name]
            assert mine is not None
            assert theirs is not None
            assert mine == pytest.approx(-theirs, abs=0.002)
    surprise, change, total = (
        a.values[name] for name in ("beat_expected", "year_change", "since_start")
    )
    assert surprise is not None
    assert change is not None
    assert total is not None
    assert surprise > 0
    assert change > total  # a lost before the window
    assert a.values["same_opponents"] is None
    assert a.values["two_halves"] is not None
    assert set(c.values.values()) == {None}


def test_no_measure_under_ten_matches_or_five_in_a_half() -> None:
    def value(early: int, late: int, name: str) -> float | None:
        weeks = [*range(60, 60 + early), *range(80, 80 + late)]
        matches = [
            one_match(number, compare.START + timedelta(weeks=week), (11, 7))
            for number, week in enumerate(weeks)
        ]
        people = [replace(PERSON, id="a"), replace(PERSON, id="b")]
        return compare.measure(world(SINGLES), people, matches)[0].values[name]

    assert value(5, 4, "year_change") is None
    assert value(5, 5, "year_change") is not None
    assert value(5, 5, "two_halves") is not None
    assert value(6, 4, "two_halves") is None


# How a measure is judged


def test_thresholds_leave_out_the_highest_level_players_in_each_band() -> None:
    rows = [
        *(row(float(value)) for value in range(1, 101)),
        *(row(float(value), matches=85) for value in range(101, 201)),
        row(900.0, change=1.14),
        row(900.0, change=-1.14),
        row(None),
    ]

    limits = compare.thresholds(rows, "year_change", "everyone", 95)

    assert limits[10] == 95.0
    assert limits[80] == 195.0
    assert compare.thresholds(rows, "year_change", "everyone", 80)[10] == 80.0
    assert compare.shows(row(96.0), "year_change", limits)
    assert not compare.shows(row(95.0), "year_change", limits)
    assert not compare.shows(row(150.0, matches=200), "year_change", limits)
    assert not compare.shows(row(1000.0, matches=20), "year_change", limits)


def test_only_established_players_count_for_that_audience() -> None:
    rows = [row(1.0), replace(row(2.0), established=False), row(None)]

    assert compare.seen(rows, "year_change", "everyone") == rows[:2]
    assert compare.seen(rows, "year_change", "established") == rows[:1]


def test_share_of_rows() -> None:
    rows = [row(1.0), row(2.0), row(3.0), row(4.0)]

    assert compare.share(rows, lambda one: (one.values["standing"] or 0) > 1) == 0.75
    assert compare.share([], lambda one: True) is None


def judged(caught: Mapping[float, float], *, level: list[Row] | None = None) -> bool:
    """Whether a measure that shows these shares of each change meets the bar."""
    rows = level or []
    for change, share in caught.items():
        rows = rows + [
            row(1.0 if n < share * 100 else 0.0, change=change) for n in range(100)
        ]
    verdict = compare.Verdict("year_change", "everyone", rows, {10: 0.5}, {10: 0.5})
    return verdict.meets_bar()


GOOD = {0.0: 0.06, 0.57: 0.5, 1.14: 0.8, -0.57: 0.01, -1.14: 0.01}


@pytest.mark.parametrize(
    ("caught", "meets"),
    [
        ({}, True),
        ({0.0: 0.07}, False),
        ({-0.57: 0.04, -1.14: 0.0}, False),
        ({0.57: 0.49}, False),
        ({1.14: 0.79}, False),
    ],
)
def test_the_bar(caught: dict[float, float], meets: bool) -> None:
    assert judged(GOOD | caught) is meets


def test_the_bar_holds_for_every_group_of_level_players() -> None:
    def level(shown: int) -> list[Row]:
        late = [row(1.0 if n < shown else 0.0) for n in range(50)]
        late = [replace(one, person=replace(one.person, join=52)) for one in late]
        return late + [row(0.0) for _ in range(400)]

    assert judged({**GOOD, 0.0: 0.0}, level=level(5))
    assert not judged({**GOOD, 0.0: 0.0}, level=level(6))


def test_improvement_caught_comes_with_the_number_of_players() -> None:
    rows = [
        row(1.0, change=1.14),
        row(0.0, change=1.14),
        row(1.0),
        row(None, change=1.14),
    ]
    verdict = compare.Verdict("year_change", "everyone", rows, {10: 0.5}, {10: 0.5})

    assert compare.CAUGHT[1.14]["52 a year"](verdict) == "50.0% (2)"
    assert compare.CAUGHT[1.14]["12 a year"](verdict) == "- (0)"
    assert compare.CAUGHT[0.57]["52 a year"](verdict) == "- (0)"


def test_the_main_table_names_the_group_with_the_most_false_alarms() -> None:
    late = replace(PERSON, join=39)
    rows = [row(0.0), row(0.0), row(1.0), row(1.0, change=1.14), row(None)]
    rows += [replace(row(value), person=late) for value in (1.0, 1.0, 0.0)]
    verdict = compare.Verdict("year_change", "everyone", rows, {10: 0.5}, {10: 0.5})
    nobody = replace(verdict, rows=[row(None)])

    cell = compare.MAIN["Group with the most false alarms"]
    assert cell(verdict) == "66.7% (3, joined 3 months before)"
    assert cell(nobody) == "-"


def test_noise_among_level_players_in_a_group() -> None:
    rows = [row(1.0), row(3.0), row(9.0, change=1.14), row(None)]
    verdict = compare.Verdict("year_change", "everyone", rows, {}, {})

    assert compare.GROUP_NOISE["52 a year"](verdict) == "1.414 (2)"
    assert compare.GROUP_NOISE["12 a year"](verdict) == "- (0)"


# The results file


def test_the_results_do_not_depend_on_the_workers(tmp_path: Path) -> None:
    texts = []
    for workers in ("1", "2"):
        path = tmp_path / f"{workers}.md"
        options = ["--output", str(path), "--seeds", "1", "--players", str(TINY)]
        compare.main([*options, "--workers", workers])
        texts.append(path.read_text(encoding="utf-8"))

    assert texts[0] == texts[1]
    text = texts[0]
    assert "do not edit" in text
    assert "90cd033631e6dc04" in text
    assert "1 of 1 test seeds" in text
    assert re.findall(r"^## (\d)", text, re.M) == list("123456")
    assert re.findall(r"^### (.*, .*)$", text.split("## 6")[1], re.M) == [
        f"{name}, {case}"
        for case in ("form SD 0.0", "form SD 0.912", "random pairing")
        for name in ("Singles", "Doubles")
    ]
    assert text.count("added after the first full run") == 2
    assert "must meet it in both" in text
    together = text.split("## 5")[1].split("## 6")[0]
    cells = re.findall(
        r"^\| (all|own change 0|established) \| (.*?) \|", together, re.M
    )
    pools = ("mixed", "lifted", "rising", "weaker newcomers")
    assert cells == 2 * [
        (who, pool) for who in ("all", "own change 0", "established") for pool in pools
    ]
    lines = text.splitlines()
    for above, below in pairwise(lines):
        if above.startswith("|") and below.startswith("|"):
            assert above.count("|") == below.count("|")
