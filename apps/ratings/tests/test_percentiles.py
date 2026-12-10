"""Rating percentiles: the refresh service (issue #57, ADR 0109).

A percentile is a count over stored ratings, never a rating: the share of
the other players in a format's population whose stored rating is
strictly lower, as a whole number from 0 to 100. The population is the
ranking candidates (``ranking_candidates``, the one eligibility function)
whose rating is not provisional. Only singles and doubles have one. A
format with fewer than ``PERCENTILE_MINIMUM_POPULATION`` players stores
none. Made-up data only.
"""

from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.matches.models import OfficialRatingFormat, RatingFormat
from apps.players import age
from apps.players.models import Player
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings import percentiles
from apps.ratings.cache import PERCENTILES_SCOPE
from apps.ratings.models import RatingPercentile, RatingState
from apps.ratings.percentiles import (
    PERCENTILE_MINIMUM_POPULATION,
    delete_percentiles_for_player,
    percentile_population,
    refresh_percentiles,
)
from apps.ratings.rankings import CATEGORY_RANKING_MESSAGE
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

CaptureOnCommit = Callable[..., Any]
AS_OF = date(2026, 3, 31)
GENERATION_KEY = f"cache-generation:{PERCENTILES_SCOPE}"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def rated(
    rating: float,
    *,
    rating_format: str = RatingFormat.SINGLES,
    established: bool = True,
    calculated_as_of: date | None = AS_OF,
    live_updates: int = 0,
    **player: Any,
) -> Player:
    """An adult in rankings with one replayed, established rating."""
    made: Player = PlayerFactory.create(**player)
    make_state(
        made,
        rating_format=rating_format,
        rating=rating,
        established=established,
        calculated_as_of=calculated_as_of,
        live_updates_since_recalculation=live_updates,
    )
    return made


def stored() -> dict[tuple[int, str], int]:
    return {
        (row.player_id, row.rating_format): row.percentile
        for row in RatingPercentile.objects.all()
    }


def percentile_of(player: Player, rating_format: str = RatingFormat.SINGLES) -> int:
    value: int = RatingPercentile.objects.get(
        player=player, rating_format=rating_format
    ).percentile
    return value


def set_privacy(player: Player, **changes: str) -> None:
    update_privacy(player=player, actor=player.account, changes=changes)


# The definition


def test_the_minimum_population_is_five() -> None:
    assert PERCENTILE_MINIMUM_POPULATION == 5


def test_the_share_of_others_rated_strictly_lower() -> None:
    ratings = [1.0, 2.0, 3.0, 3.0, 4.0, 5.0]
    players = [rated(value) for value in ratings]

    refresh_percentiles()

    # Six players: each counts the five others. Equal ratings share a value.
    assert [percentile_of(player) for player in players] == [0, 20, 40, 40, 80, 100]


def test_integer_math_floors_the_share() -> None:
    # Seven players: each counts six others, so 1/6 is 16, never 17.
    players = [rated(float(value)) for value in range(7)]

    refresh_percentiles()

    assert [percentile_of(player) for player in players] == [0, 16, 33, 50, 66, 83, 100]


def test_stored_values_are_compared_exactly() -> None:
    low = rated(3.5)
    high = rated(3.5000000001)
    for value in (1.0, 2.0, 5.0):
        rated(value)

    refresh_percentiles()

    assert percentile_of(low) == 50
    assert percentile_of(high) == 75


def test_everyone_equal_gets_zero() -> None:
    players = [rated(4.0) for _ in range(5)]

    refresh_percentiles()

    assert {percentile_of(player) for player in players} == {0}


def test_singles_and_doubles_are_counted_apart() -> None:
    singles = [rated(float(value)) for value in range(5)]
    doubles = [
        rated(float(10 - value), rating_format=RatingFormat.DOUBLES)
        for value in range(5)
    ]

    refresh_percentiles()

    assert [percentile_of(p) for p in singles] == [0, 25, 50, 75, 100]
    assert [percentile_of(p, RatingFormat.DOUBLES) for p in doubles] == [
        100,
        75,
        50,
        25,
        0,
    ]


@pytest.mark.parametrize(
    "rating_format",
    [RatingFormat.MIXED_DOUBLES, RatingFormat.DOUBLES_MEN, RatingFormat.DOUBLES_WOMEN],
)
def test_a_category_format_never_has_one(rating_format: str) -> None:
    for value in range(6):
        rated(float(value), rating_format=rating_format)

    refresh_percentiles()

    assert stored() == {}


def test_the_population_refuses_a_category_format() -> None:
    with pytest.raises(ValueError, match=CATEGORY_RANKING_MESSAGE):
        percentile_population(RatingFormat.MIXED_DOUBLES)


# The minimum population


def test_fewer_than_five_store_nothing() -> None:
    for value in range(4):
        rated(float(value))

    outcome = refresh_percentiles()

    assert stored() == {}
    assert outcome.stored == 0


def test_five_store_a_value_each() -> None:
    for value in range(5):
        rated(float(value))

    outcome = refresh_percentiles()

    assert len(stored()) == 5
    assert outcome.stored == 5


def test_a_format_that_falls_under_the_minimum_loses_every_value() -> None:
    players = [rated(float(value)) for value in range(5)]
    refresh_percentiles()
    set_privacy(players[0], ranking_visibility="private")

    outcome = refresh_percentiles()

    assert stored() == {}
    assert outcome.removed == 5


# Who is in the population


def five_others() -> list[Player]:
    return [rated(float(value)) for value in (1.0, 2.0, 3.0, 4.0, 5.0)]


def assert_left_out(player: Player) -> None:
    refresh_percentiles()

    assert not RatingPercentile.objects.filter(player=player).exists()
    # The five others count only each other: four others each.
    assert sorted(stored().values()) == [0, 25, 50, 75, 100]


def test_a_rating_never_replayed_is_left_out() -> None:
    five_others()
    assert_left_out(rated(9.0, calculated_as_of=None))


def test_a_rating_with_live_updates_since_the_replay_is_left_out() -> None:
    five_others()
    assert_left_out(rated(9.0, live_updates=1))


def test_a_rating_that_is_not_established_is_left_out() -> None:
    five_others()
    assert_left_out(rated(9.0, established=False))


def test_an_adult_who_left_rankings_is_left_out() -> None:
    five_others()
    gone = rated(9.0)
    set_privacy(gone, ranking_visibility="private")
    assert_left_out(gone)


def test_a_player_aged_13_to_17_is_left_out_by_the_rankings_lock() -> None:
    # Not an age test: the ranking setting is private and locked before
    # 18, so the player is not in rankings (ADR 0123).
    five_others()
    minor = rated(9.0, minor=True)
    assert minor.privacy.ranking_visibility == "private"
    assert_left_out(minor)


def test_an_inactive_account_is_left_out() -> None:
    five_others()
    gone = rated(9.0)
    get_user_model().objects.filter(pk=gone.account_id).update(is_active=False)
    assert_left_out(gone)


@pytest.mark.parametrize("field", ["birth_year", "birth_month"])
def test_a_removed_birth_year_or_month_is_left_out(field: str) -> None:
    five_others()
    removed = rated(9.0)
    Player.objects.filter(pk=removed.pk).update(**{field: None})
    assert_left_out(removed)


def test_no_age_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    five_others()
    minor = rated(9.0, minor=True)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("A percentile must not read an age.")

    monkeypatch.setattr(age, "age_limit_date", refuse)
    monkeypatch.setattr(age, "is_minor", refuse)
    monkeypatch.setattr(age, "age_on", refuse, raising=False)

    assert_left_out(minor)


# Writes


def test_a_second_refresh_with_nothing_changed_writes_nothing() -> None:
    five_others()
    refresh_percentiles()
    before = {row.pk: row.refreshed_at for row in RatingPercentile.objects.all()}

    outcome = refresh_percentiles()

    assert outcome.changed == 0
    assert outcome.removed == 0
    assert {row.pk: row.refreshed_at for row in RatingPercentile.objects.all()} == (
        before
    )


def test_a_changed_value_is_updated_in_place() -> None:
    players = five_others()
    refresh_percentiles()
    row = RatingPercentile.objects.get(player=players[0])
    newcomer = rated(0.5)

    outcome = refresh_percentiles()

    row.refresh_from_db()
    # Five players now rate lower than the top one; the bottom one moved.
    assert row.percentile == 20
    assert percentile_of(newcomer) == 0
    assert outcome.changed == 5
    assert outcome.removed == 0
    assert outcome.stored == 6


def test_a_player_who_leaves_loses_the_stored_value() -> None:
    players = five_others()
    stays = rated(9.0)
    refresh_percentiles()
    set_privacy(players[0], ranking_visibility="private")

    outcome = refresh_percentiles()

    assert not RatingPercentile.objects.filter(player=players[0]).exists()
    assert percentile_of(stays) == 100
    assert outcome.removed == 1


def test_the_refresh_holds_a_transaction_lock() -> None:
    five_others()

    with CaptureQueriesContext(connection) as queries:
        refresh_percentiles()

    assert any("pg_advisory_xact_lock" in q["sql"] for q in queries.captured_queries)


def test_no_encrypted_player_field_is_selected() -> None:
    five_others()

    with CaptureQueriesContext(connection) as queries:
        refresh_percentiles()

    for query in queries.captured_queries:
        select = query["sql"].split(" FROM ", 1)[0]
        for column in ("birth_year", "birth_month", "first_name", "last_name"):
            assert column not in select


# The cache scope


def test_a_refresh_that_changes_something_clears_the_scope_after_commit(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    cache.set(GENERATION_KEY, "old-token")

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        refresh_percentiles()
        assert cache.get(GENERATION_KEY) == "old-token"

    for callback in callbacks:
        callback()
    assert cache.get(GENERATION_KEY) is None


def test_a_refresh_that_changes_nothing_clears_nothing(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    five_others()
    with django_capture_on_commit_callbacks(execute=True):
        refresh_percentiles()
    cache.set(GENERATION_KEY, "kept-token")

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        refresh_percentiles()

    assert callbacks == []
    assert cache.get(GENERATION_KEY) == "kept-token"


# The model


def test_one_row_per_player_and_format() -> None:
    player = rated(4.0)
    RatingPercentile.objects.create(
        player=player, rating_format=RatingFormat.SINGLES, percentile=10
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        RatingPercentile.objects.create(
            player=player, rating_format=RatingFormat.SINGLES, percentile=20
        )


def test_the_database_refuses_a_value_over_100() -> None:
    player = rated(4.0)

    with pytest.raises(IntegrityError), transaction.atomic():
        RatingPercentile.objects.create(
            player=player, rating_format=RatingFormat.SINGLES, percentile=101
        )


def test_the_database_refuses_a_category_format() -> None:
    player = rated(4.0)

    with pytest.raises(IntegrityError), transaction.atomic():
        RatingPercentile.objects.create(
            player=player, rating_format=RatingFormat.MIXED_DOUBLES, percentile=50
        )


def test_str_names_no_player() -> None:
    player = rated(4.0)
    row = RatingPercentile.objects.create(
        player=player, rating_format=RatingFormat.SINGLES, percentile=50
    )

    text = str(row)

    assert player.public_code not in text
    assert player.display_name not in text
    assert "singles" in text


def test_the_population_is_ranking_candidates_that_are_not_provisional() -> None:
    shown = rated(4.0)
    rated(4.0, calculated_as_of=None)
    rated(4.0, live_updates=2)

    population = percentile_population(RatingFormat.SINGLES)

    assert list(population.values_list("player_id", flat=True)) == [shown.pk]
    assert all(
        not state.provisional for state in RatingState.objects.filter(player=shown)
    )


def test_a_player_who_leaves_during_a_refresh_keeps_no_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Account deletion can commit after the refresh read the population
    # and before it writes; the refresh's write then waits for it. The
    # refresh drops every row whose player is no longer in the population
    # before it commits.
    players = five_others()
    gone = rated(9.0)
    computed = percentiles._computed

    def computed_then_leave(rating_format: OfficialRatingFormat) -> dict[int, int]:
        found = computed(rating_format)
        get_user_model().objects.filter(pk=gone.account_id).update(is_active=False)
        return found

    monkeypatch.setattr(percentiles, "_computed", computed_then_leave)

    outcome = refresh_percentiles()

    assert not RatingPercentile.objects.filter(player=gone).exists()
    assert RatingPercentile.objects.filter(player__in=players).count() == 5
    assert outcome.removed == 1
    assert outcome.stored == 5


def test_delete_percentiles_for_player_removes_only_that_players_rows() -> None:
    players = five_others()
    refresh_percentiles()

    delete_percentiles_for_player(players[0].pk)

    assert not RatingPercentile.objects.filter(player=players[0]).exists()
    assert RatingPercentile.objects.count() == 4
