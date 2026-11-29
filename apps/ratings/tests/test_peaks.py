"""A player's peak ratings (issue #174): ``apps.ratings.peaks``.

The window peak is the highest replay rating whose replay falls in the
window, and the lifetime high the highest replay rating ever, each per
rating format the player has a current rating in. Live updates and
removed rows never count, and an empty window gives no window peak, never
the current rating. Ties go to the earliest replay. Made-up data only.
"""

from datetime import date, timedelta

import pytest
from django.utils import timezone
from pytest_django import DjangoAssertNumQueries

from apps.matches.models import MatchFormat, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind, RatingHistory
from apps.ratings.peaks import peak_ratings
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_replay, make_state

pytestmark = pytest.mark.django_db

TODAY = date(2026, 11, 29)
WINDOW = 365
WINDOW_START = TODAY - timedelta(days=WINDOW)


def replay_row(
    player: Player,
    as_of: date,
    rating: float,
    rating_format: str = RatingFormat.DOUBLES,
    **overrides: object,
) -> RatingHistory:
    """A replay history row of a new replay dated ``as_of``."""
    return make_history(
        player,
        rating_format=rating_format,
        rating=rating,
        calculated_as_of=as_of,
        replay=make_replay(as_of=as_of),
        **overrides,
    )


@pytest.fixture
def player() -> Player:
    subject: Player = PlayerFactory.create()
    make_state(subject, rating=1400.0)
    return subject


def test_the_peak_stays_after_the_rating_drops(player: Player) -> None:
    high = replay_row(player, TODAY - timedelta(days=100), 1600.0)
    replay_row(player, TODAY - timedelta(days=10), 1400.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    peaks = found.formats[RatingFormat.DOUBLES]
    assert peaks.window_peak == high
    assert peaks.lifetime_high == high


def test_the_window_includes_its_first_day(player: Player) -> None:
    edge = replay_row(player, WINDOW_START, 1600.0)
    replay_row(player, TODAY, 1400.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert found.formats[RatingFormat.DOUBLES].window_peak == edge


def test_a_peak_older_than_the_window_leaves_it(player: Player) -> None:
    old = replay_row(player, WINDOW_START - timedelta(days=1), 1600.0)
    recent = replay_row(player, TODAY, 1400.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    peaks = found.formats[RatingFormat.DOUBLES]
    assert peaks.window_peak == recent
    assert peaks.lifetime_high == old


def test_no_replay_in_the_window_gives_no_window_peak(player: Player) -> None:
    old = replay_row(player, WINDOW_START - timedelta(days=1), 1600.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    peaks = found.formats[RatingFormat.DOUBLES]
    assert peaks.window_peak is None
    assert peaks.lifetime_high == old


def test_a_replay_dated_after_today_is_in_the_window(player: Player) -> None:
    # replay_as_of() can be a day past today (a match played later in UTC).
    ahead = replay_row(player, TODAY + timedelta(days=1), 1600.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert found.formats[RatingFormat.DOUBLES].window_peak == ahead


def test_the_window_follows_window_days(player: Player) -> None:
    replay_row(player, TODAY - timedelta(days=40), 1600.0)
    recent = replay_row(player, TODAY - timedelta(days=5), 1400.0)

    found = peak_ratings(player, window_days=30, today=TODAY)

    assert found.window_days == 30
    assert found.window_start == TODAY - timedelta(days=30)
    assert found.formats[RatingFormat.DOUBLES].window_peak == recent


def test_today_defaults_to_the_utc_date(player: Player) -> None:
    found = peak_ratings(player, window_days=WINDOW)

    assert found.window_start == timezone.now().date() - timedelta(days=WINDOW)


def test_a_higher_live_update_is_never_a_peak(player: Player) -> None:
    replayed = replay_row(player, TODAY - timedelta(days=3), 1500.0)
    match, _ = saved_match(
        match_format=MatchFormat.DOUBLES,
        rating_format=RatingFormat.DOUBLES,
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        rating=1900.0,
        delta=400.0,
        calculated_as_of=TODAY - timedelta(days=3),
        live_updates_since_recalculation=1,
    )

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    peaks = found.formats[RatingFormat.DOUBLES]
    assert peaks.window_peak == replayed
    assert peaks.lifetime_high == replayed


def test_a_removed_row_is_never_a_peak(player: Player) -> None:
    # The removed row holds the values removed; a later replay rated the
    # player again (the fixture's state).
    make_history(
        player,
        kind=RatingChangeKind.REMOVED,
        replay=make_replay(as_of=TODAY - timedelta(days=3)),
        rating=1900.0,
        calculated_as_of=TODAY - timedelta(days=3),
    )
    replayed = replay_row(player, TODAY - timedelta(days=2), 1500.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert found.formats[RatingFormat.DOUBLES].lifetime_high == replayed


def test_a_tie_goes_to_the_earliest_replay(player: Player) -> None:
    replay_row(player, TODAY - timedelta(days=5), 1600.0)
    first = replay_row(player, TODAY - timedelta(days=50), 1600.0)
    replay_row(player, TODAY - timedelta(days=20), 1600.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    peaks = found.formats[RatingFormat.DOUBLES]
    assert peaks.window_peak == first
    assert peaks.lifetime_high == first


def test_values_are_compared_as_stored(player: Player) -> None:
    replay_row(player, TODAY - timedelta(days=5), 1600.0)
    higher = replay_row(player, TODAY - timedelta(days=4), 1600.0000001)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert found.formats[RatingFormat.DOUBLES].lifetime_high == higher


def test_each_format_has_its_own_peak(player: Player) -> None:
    make_state(player, rating_format=RatingFormat.SINGLES)
    doubles = replay_row(player, TODAY - timedelta(days=5), 1600.0)
    singles = replay_row(
        player, TODAY - timedelta(days=5), 1200.0, RatingFormat.SINGLES
    )
    replay_row(player, TODAY - timedelta(days=4), 1100.0, RatingFormat.SINGLES)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert set(found.formats) == {RatingFormat.DOUBLES, RatingFormat.SINGLES}
    assert found.formats[RatingFormat.DOUBLES].lifetime_high == doubles
    assert found.formats[RatingFormat.SINGLES].lifetime_high == singles


def test_a_format_without_a_current_rating_has_no_peak(player: Player) -> None:
    # A replay removed the singles rating; its history rows stay.
    replay_row(player, TODAY - timedelta(days=5), 1600.0, RatingFormat.SINGLES)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert set(found.formats) == set()


def test_another_players_rows_are_not_counted(player: Player) -> None:
    mine = replay_row(player, TODAY - timedelta(days=5), 1400.0)
    other = PlayerFactory.create()
    make_state(other)
    replay_row(other, TODAY - timedelta(days=5), 2000.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert found.formats[RatingFormat.DOUBLES].lifetime_high == mine


def test_a_player_with_no_replay_has_no_peak() -> None:
    subject = PlayerFactory.create()
    make_state(subject)

    found = peak_ratings(subject, window_days=WINDOW, today=TODAY)

    assert found.formats == {}


def test_the_peak_loads_its_replay(
    player: Player, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    high = replay_row(player, TODAY - timedelta(days=5), 1600.0)

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    peaks = found.formats[RatingFormat.DOUBLES]
    with django_assert_num_queries(0):
        assert peaks.lifetime_high.replay == high.replay
        assert peaks.window_peak is not None
        assert peaks.window_peak.replay == high.replay


@pytest.mark.parametrize("rows", [1, 20])
def test_a_fixed_number_of_queries(
    player: Player, rows: int, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    make_state(player, rating_format=RatingFormat.SINGLES)
    for day in range(rows):
        for rating_format in (RatingFormat.DOUBLES, RatingFormat.SINGLES):
            replay_row(player, TODAY - timedelta(days=day), 1000.0 + day, rating_format)

    with django_assert_num_queries(2):
        found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert set(found.formats) == {RatingFormat.DOUBLES, RatingFormat.SINGLES}


def test_a_removal_in_another_format_hides_nothing(player: Player) -> None:
    kept = replay_row(player, TODAY - timedelta(days=5), 1600.0)
    make_history(
        player,
        kind=RatingChangeKind.REMOVED,
        rating_format=RatingFormat.SINGLES,
        replay=make_replay(as_of=TODAY - timedelta(days=2)),
        calculated_as_of=TODAY - timedelta(days=2),
    )

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert found.formats[RatingFormat.DOUBLES].lifetime_high == kept


def test_another_formats_parameter_set_does_not_count(player: Player) -> None:
    # The doubles state is on the default fingerprint; singles moved on.
    make_state(player, rating_format=RatingFormat.SINGLES, parameter_fingerprint="new")
    doubles = replay_row(player, TODAY - timedelta(days=5), 1600.0)
    replay_row(
        player,
        TODAY - timedelta(days=5),
        1200.0,
        RatingFormat.SINGLES,
        parameter_fingerprint="old",
    )

    found = peak_ratings(player, window_days=WINDOW, today=TODAY)

    assert set(found.formats) == {RatingFormat.DOUBLES}
    assert found.formats[RatingFormat.DOUBLES].lifetime_high == doubles
