"""The rating and the change OPEN sends for a stored one (#863, ADR 0170).

The expected numbers are the engine's own ``shown_rating`` and the decision's
table, never a formula written here. Made-up data only.
"""

import math

import open_engine
import pytest

from apps.matches.models import Match, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import engine_adapter
from apps.ratings.models import RatingChangeKind, RatingHistory
from apps.ratings.shown import (
    shown_change,
    shown_history_change,
    shown_rating,
    with_rating_before,
)
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_replay

LIVE = RatingChangeKind.LIVE_UPDATE
# (real before, real after, change sent): the table in ADR 0170.
TABLE = [
    (1.80, 1.81, 0.01),
    (1.50, 1.52, 0.0),
    (1.98, 2.03, 0.02),
    (2.04, 1.95, -0.03),
    (2.48, 2.53, 0.05),
]


@pytest.mark.parametrize("rating", [0.0, 1.2, 1.999, 2.0, 2.4999, 2.5, 3.512, 8.0])
def test_a_later_set_goes_through_the_engines_function(rating: float) -> None:
    expected = open_engine.shown_rating(rating)
    assert engine_adapter.shown_rating(rating) == expected
    assert shown_rating(rating, "v2") == expected
    assert expected >= 2.0


@pytest.mark.parametrize("rating", [1.2, 2.0, 2.3, 2.5, 3.512])
def test_a_v1_rating_is_sent_as_stored(rating: float) -> None:
    assert shown_rating(rating, "v1") == rating


@pytest.mark.parametrize("params_version", [None, "", "v3", "V1"])
def test_a_set_that_is_not_known_gets_the_floor(params_version: str | None) -> None:
    assert shown_rating(1.4, params_version) == open_engine.shown_rating(1.4)


def test_from_2_5_up_the_rating_is_the_stored_one() -> None:
    assert shown_rating(2.5, "v2") == 2.5
    assert shown_rating(2.501, "v2") == 2.501
    assert 2.0 < shown_rating(2.499, "v2") < 2.5


def test_a_whole_number_read_from_json_is_a_rating_too() -> None:
    sent = shown_rating(3, "v2")
    assert sent == 3.0
    assert isinstance(sent, float)


@pytest.mark.parametrize(("before", "after", "expected"), TABLE)
def test_the_changes_of_the_decisions_table(
    before: float, after: float, expected: float
) -> None:
    sent = shown_change(before, after, delta=after - before, params_version="v2")
    assert sent == expected


def test_above_2_5_a_change_is_also_the_difference_at_two_decimals() -> None:
    sent = shown_change(3.004, 3.006, delta=0.00213, params_version="v2")
    assert sent == 0.01


def test_no_change_is_never_minus_zero() -> None:
    sent = shown_change(1.52, 1.5, delta=-0.02, params_version="v2")
    assert sent == 0.0
    assert math.copysign(1, sent) == 1


def test_a_v1_change_is_the_engines_delta() -> None:
    assert shown_change(3.0, 3.1, delta=0.09987, params_version="v1") == 0.09987
    assert shown_change(None, 3.1, delta=None, params_version="v1") is None


def test_a_change_with_no_rating_before_is_never_the_real_delta() -> None:
    assert shown_change(None, 1.9, delta=0.1, params_version="v2") is None


# The rating before a history row.


@pytest.fixture
def player(db: None) -> Player:
    player: Player = PlayerFactory.create()
    return player


def _match(player: Player) -> Match:
    other: Player = PlayerFactory.create()
    match, _ = saved_match(
        match_format="singles", players={Team.A: [player], Team.B: [other]}
    )
    return match


def _row(player: Player, rating: float, **overrides: object) -> RatingHistory:
    """A singles row of set v2. Give ``delta`` for a live update's."""
    values: dict[str, object] = {
        "rating_format": RatingFormat.SINGLES,
        "rating": rating,
        "params_version": "v2",
    }
    if "delta" in overrides:
        values |= {"kind": LIVE, "match": _match(player)}
    return make_history(player, **(values | overrides))


def _sent(row: RatingHistory) -> float | None:
    found = with_rating_before(RatingHistory.objects.filter(pk=row.pk)).get()
    return shown_history_change(found)


@pytest.mark.django_db
def test_the_rating_before_is_the_players_previous_row(player: Player) -> None:
    _row(player, 1.4)
    _row(player, 1.5)
    # Rows that are not the previous one: another format, and another player.
    _row(player, 4.0, rating_format=RatingFormat.DOUBLES)
    _row(PlayerFactory.create(), 5.0)
    # The delta does not fit the rows, so an answer made from it would show.
    row = _row(player, 2.1, delta=0.9)
    _row(player, 6.0)

    assert _sent(row) == shown_change(1.5, 2.1, delta=None, params_version="v2")
    assert _sent(row) == 0.15


@pytest.mark.django_db
def test_a_first_row_takes_the_change_off_the_rating(player: Player) -> None:
    row = _row(player, 1.95, delta=-0.09004)
    assert _sent(row) == -0.03  # From 2.04.


@pytest.mark.django_db
def test_a_row_after_a_removal_takes_the_change_off_the_rating(player: Player) -> None:
    _row(player, 4.0, kind=RatingChangeKind.REMOVED, replay=make_replay())
    row = _row(player, 1.95, delta=-0.09004)
    assert _sent(row) == -0.03


@pytest.mark.django_db
def test_a_row_after_one_of_another_set_has_no_change(player: Player) -> None:
    _row(player, 3.0, params_version="v1")
    assert _sent(_row(player, 1.95, delta=-0.09)) is None


@pytest.mark.django_db
def test_a_live_row_with_no_delta_has_no_change(player: Player) -> None:
    assert _sent(_row(player, 1.95, delta=None)) is None


@pytest.mark.django_db
def test_a_replay_row_and_a_removed_row_have_no_change(player: Player) -> None:
    _row(player, 1.4)
    assert _sent(_row(player, 1.9)) is None
    removed = _row(player, 1.9, kind=RatingChangeKind.REMOVED, replay=make_replay())
    assert _sent(removed) is None


@pytest.mark.django_db
def test_a_v1_row_keeps_its_delta_whatever_is_before_it(player: Player) -> None:
    _row(player, 3.0, params_version="v2")
    row = _row(player, 3.3, delta=0.12345, params_version="v1")
    assert _sent(row) == 0.12345


@pytest.mark.django_db
def test_the_rating_before_adds_no_query(
    player: Player, django_assert_num_queries: object
) -> None:
    for number in range(3):
        _row(player, 1.5 + number / 10, delta=0.1)
    with django_assert_num_queries(1):  # type: ignore[operator]
        for row in with_rating_before(RatingHistory.objects.all()):
            shown_history_change(row)
