"""A player's stored rating before and after a calendar month (#782).

``month_ratings`` follows the rules of ``year_ratings``, which
``test_year_ratings.py`` covers. These tests are about the month's dates and
the cases that a month makes more common. Made-up data only.
"""

from datetime import date
from typing import TYPE_CHECKING, Any

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, RatingFormat, Team
from apps.matches.tests.factories import raw_update
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingHistory
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history
from apps.ratings.year_ratings import YearRating, month_ratings

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

SINGLES = RatingFormat.SINGLES
AUGUST = date(2026, 8, 15)
SEPTEMBER = date(2026, 9, 10)
OCTOBER = date(2026, 10, 3)


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


def single(me: Player, on: date) -> Match:
    """A confirmed singles match of ``me`` against a made-up player."""
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [me], Team.B: [PlayerFactory.create()]},
        played_on=on,
    )
    return match


def row(me: Player, last_played: date, played: int, **values: Any) -> RatingHistory:
    """A stored singles history row of ``me``, recorded now."""
    values.setdefault("rating_format", SINGLES)
    return make_history(me, last_played=last_played, matches_played=played, **values)


def of(me: Player, year: int = 2026, month: int = 9) -> list[YearRating]:
    return month_ratings(me.account, year, month)


def test_before_and_after_are_the_newest_rows_around_the_month(me: Player) -> None:
    single(me, AUGUST)
    before = row(me, AUGUST, 1)
    single(me, SEPTEMBER)
    row(me, SEPTEMBER, 2)
    single(me, date(2026, 9, 20))
    after = row(me, date(2026, 9, 20), 3)
    single(me, OCTOBER)
    row(me, OCTOBER, 4)

    assert of(me) == [YearRating(SINGLES, before, after, first_rated=False)]


@pytest.mark.parametrize(
    ("year", "month", "first_day", "last_day", "next_day"),
    [
        (2026, 9, date(2026, 9, 1), date(2026, 9, 30), date(2026, 10, 1)),
        (2026, 12, date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 1)),
        (2027, 2, date(2027, 2, 1), date(2027, 2, 28), date(2027, 3, 1)),
        (2028, 2, date(2028, 2, 1), date(2028, 2, 29), date(2028, 3, 1)),
    ],
)
def test_the_month_holds_its_first_and_last_day(
    me: Player, year: int, month: int, first_day: date, last_day: date, next_day: date
) -> None:
    single(me, first_day)
    first = row(me, first_day, 1)
    single(me, last_day)
    last = row(me, last_day, 2)
    single(me, next_day)
    later = row(me, next_day, 3)

    assert of(me, year, month) == [YearRating(SINGLES, first, last, first_rated=True)]
    assert of(me, next_day.year, next_day.month) == [
        YearRating(SINGLES, last, later, first_rated=False)
    ]


def test_the_first_rating_ever_can_be_the_only_one_of_the_month(me: Player) -> None:
    single(me, SEPTEMBER)
    only = row(me, SEPTEMBER, 1)

    assert of(me) == [YearRating(SINGLES, None, only, first_rated=True)]


def test_both_official_formats_are_listed(me: Player) -> None:
    single(me, SEPTEMBER)
    singles = row(me, SEPTEMBER, 1)
    partner, first, second = (PlayerFactory.create() for _ in range(3))
    saved_match(
        players={Team.A: [me, partner], Team.B: [first, second]}, played_on=SEPTEMBER
    )
    doubles = row(me, SEPTEMBER, 1, rating_format=RatingFormat.DOUBLES)

    assert of(me) == [
        YearRating(SINGLES, None, singles, first_rated=True),
        YearRating(RatingFormat.DOUBLES, None, doubles, first_rated=True),
    ]


def test_a_voided_match_leaves_the_format_out_once_a_later_month_is_rated(
    me: Player,
) -> None:
    single(me, AUGUST)
    row(me, AUGUST, 1)
    gone = single(me, SEPTEMBER)
    row(me, SEPTEMBER, 2)
    single(me, OCTOBER)
    row(me, OCTOBER, 3)
    raw_update(gone, status=MatchStatus.VOIDED)
    # The replay's new row belongs to October, so September gets none.
    row(me, OCTOBER, 2)

    assert of(me) == []
    # The newest rating from before October rests on the voided match too.
    assert of(me, month=10) == []


def test_a_month_with_no_rated_match_has_no_rating(me: Player) -> None:
    single(me, AUGUST)
    row(me, AUGUST, 1)

    assert of(me) == []


@pytest.mark.parametrize(("year", "month"), [(1, 1), (9999, 12)])
def test_the_first_and_last_months_are_answered(
    me: Player, year: int, month: int
) -> None:
    single(me, SEPTEMBER)
    row(me, SEPTEMBER, 1)

    assert of(me, year, month) == []


def test_an_account_with_no_player_has_no_rating() -> None:
    assert month_ratings(UserFactory.create(), 2026, 9) == []


def test_the_queries_do_not_grow_with_matches_or_rows(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    single(me, AUGUST)
    row(me, AUGUST, 1)
    single(me, SEPTEMBER)
    row(me, SEPTEMBER, 2)
    with django_assert_num_queries(4):
        assert len(of(me)) == 1

    for played in range(3, 9):
        single(me, SEPTEMBER)
        row(me, SEPTEMBER, played)
    with django_assert_num_queries(4):
        assert len(of(me)) == 1
