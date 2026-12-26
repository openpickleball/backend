"""The read of players' peak ratings (issue #174, ADR 0079).

``player_peaks()`` and ``partner_peaks()`` give the highest stored
``rating_after`` of a player's match updates, per rating format: one from
matches played in the window, and one over all of them. Only a match that
left the player with a reliability of ``RELIABLE_FROM`` or more counts
(#866). Made-up rows only:
``test_peaks_after_void_and_correction.py`` uses real matches and replays.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.test import override_settings
from django.utils import timezone
from pytest_django import DjangoAssertNumQueries

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import (
    FlagReason,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import raw_update
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingReplay
from apps.ratings.peaks import (
    FormatPeaks,
    Peak,
    PeakRatings,
    PeakReplay,
    partner_peaks,
    player_peaks,
)
from apps.ratings.reliability import RELIABLE_FROM
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_match_update, make_replay

pytestmark = pytest.mark.django_db

TODAY = date(2026, 6, 30)
WINDOW_START = date(2025, 6, 30)
RECENT = date(2026, 5, 1)
OLD = date(2024, 5, 1)
ONE_DAY = timedelta(days=1)
SINGLES = RatingFormat.SINGLES
DOUBLES = RatingFormat.DOUBLES


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def replay() -> RatingReplay:
    return make_replay()


def rated(
    me: Player,
    replay: RatingReplay | None,
    rating: float,
    *,
    on: date = RECENT,
    reliability: float = 80.0,
    opponent: Player | None = None,
    theirs: tuple[float, float] = (3.0, 20.0),
    **match: Any,
) -> str:
    """A singles match of ``me`` with one update row. Returns its code."""
    other = opponent or PlayerFactory.create()
    made, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [me], Team.B: [other]},
        played_on=on,
        **match,
    )
    make_match_update(
        made, replay, {me: (rating, reliability), other: theirs}, rating_format=SINGLES
    )
    return str(made.public_code)


def own(me: Player, today: date = TODAY) -> PeakRatings:
    return player_peaks(me, me.account, formats=tuple(RatingFormat), today=today)


def singles(me: Player, today: date = TODAY) -> FormatPeaks:
    return own(me, today).formats[SINGLES]


# The values


def test_a_peak_is_the_highest_stored_rating_with_its_own_reliability(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 3.5, reliability=70.0)
    rated(me, replay, 4.125, reliability=85.5, on=RECENT + ONE_DAY)
    rated(me, replay, 3.75, reliability=95.0, on=RECENT + 2 * ONE_DAY)

    best = Peak(rating=4.125, reliability=85.5, reached_on=RECENT + ONE_DAY)
    assert singles(me) == FormatPeaks(window_peak=best, lifetime_high=best)


def test_an_older_higher_peak_is_only_the_lifetime_high(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 4.5, reliability=61.0, on=OLD)
    rated(me, replay, 4.0, reliability=78.0)

    assert singles(me) == FormatPeaks(
        window_peak=Peak(4.0, 78.0, RECENT), lifetime_high=Peak(4.5, 61.0, OLD)
    )


def test_an_older_lower_peak_is_neither(me: Player, replay: RatingReplay) -> None:
    rated(me, replay, 3.0, on=OLD)
    rated(me, replay, 4.0)

    assert singles(me).lifetime_high == singles(me).window_peak
    assert singles(me).lifetime_high.rating == 4.0


def test_with_no_match_in_the_window_the_window_peak_is_null(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 4.5, on=OLD)

    assert singles(me).window_peak is None
    assert singles(me).lifetime_high.rating == 4.5


def test_a_match_on_the_first_day_of_the_window_counts(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 4.5, on=WINDOW_START)
    rated(me, replay, 4.0)

    assert own(me).window_start == WINDOW_START
    window_peak = singles(me).window_peak
    assert window_peak is not None
    assert window_peak.rating == 4.5
    # The next day the match has left the window.
    window_peak = singles(me, TODAY + ONE_DAY).window_peak
    assert window_peak is not None
    assert window_peak.rating == 4.0
    assert singles(me, TODAY + ONE_DAY).lifetime_high.rating == 4.5


def test_the_window_has_no_upper_bound(me: Player, replay: RatingReplay) -> None:
    rated(me, replay, 4.5, on=TODAY + ONE_DAY)

    window_peak = singles(me).window_peak
    assert window_peak is not None
    assert window_peak.rating == 4.5


def test_values_are_compared_as_stored(me: Player, replay: RatingReplay) -> None:
    # Neighbouring floats: a rounded or text comparison would tie them.
    low, high = 4.123456789012344, 4.123456789012345
    rated(me, replay, high, on=RECENT + ONE_DAY)
    rated(me, replay, low, on=RECENT)
    rated(me, replay, 10.0, on=RECENT - ONE_DAY, reliability=62.5)
    rated(me, replay, 9.5, on=RECENT - 2 * ONE_DAY)

    # 10 comes after 9.5: a number, not text.
    assert singles(me).lifetime_high.rating == 10.0
    other: Player = PlayerFactory.create()
    rated(other, replay, high, on=RECENT + ONE_DAY)
    rated(other, replay, low, on=RECENT)
    assert singles(other).lifetime_high.rating == high


def test_a_negative_rating_is_a_peak_too(me: Player, replay: RatingReplay) -> None:
    rated(me, replay, -0.5)

    assert singles(me).lifetime_high.rating == -0.5


# The minimum reliability (#866)


@pytest.mark.parametrize("on", [RECENT, OLD])
def test_a_match_counts_from_the_minimum_reliability(
    me: Player, replay: RatingReplay, on: date
) -> None:
    rated(me, replay, 4.5, reliability=59.9, on=on)
    assert own(me).formats == {}
    assert own(me).replay is None

    rated(me, replay, 4.0, reliability=60.0, on=on)

    best = Peak(4.0, 60.0, on)
    assert singles(me) == FormatPeaks(best if on == RECENT else None, best)


def test_a_higher_unreliable_match_leaves_the_highest_reliable_one(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 6.0, reliability=12.0, on=RECENT - ONE_DAY)
    rated(me, replay, 5.0, reliability=59.9, on=RECENT)
    rated(me, replay, 4.0, reliability=61.5, on=RECENT + ONE_DAY)
    rated(me, replay, 3.5, reliability=75.0, on=RECENT + 2 * ONE_DAY)

    best = Peak(4.0, 61.5, RECENT + ONE_DAY)
    assert singles(me) == FormatPeaks(best, best)
    partners = partner_peaks({me.pk}, today=TODAY)[me.pk]
    undated = Peak(4.0, 61.5, None)
    assert partners.formats == {SINGLES: FormatPeaks(undated, undated)}


def test_each_format_is_held_to_its_own_reliability(
    me: Player, replay: RatingReplay
) -> None:
    # One match, reliable in overall doubles and not yet in its category.
    _mixed(me, replay, category=(4.5, 59.9))
    assert set(own(me).formats) == {DOUBLES}

    _mixed(me, replay, category=(4.25, 60.0), on=RECENT + ONE_DAY)

    best = Peak(4.25, 60.0, RECENT + ONE_DAY)
    assert own(me).formats[RatingFormat.MIXED_DOUBLES] == FormatPeaks(best, best)


def test_an_unreliable_match_in_the_window_is_no_window_peak(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 4.0, reliability=70.0, on=OLD)
    rated(me, replay, 5.0, reliability=59.9)

    assert singles(me) == FormatPeaks(None, Peak(4.0, 70.0, OLD))
    partners = partner_peaks({me.pk}, today=TODAY)[me.pk]
    assert partners.formats == {SINGLES: FormatPeaks(None, Peak(4.0, 70.0, None))}


def test_only_the_players_own_reliability_counts(
    me: Player, replay: RatingReplay
) -> None:
    opponent: Player = PlayerFactory.create()
    rated(me, replay, 4.0, reliability=59.9, opponent=opponent, theirs=(3.0, 90.0))

    assert own(me).formats == {}
    assert singles(opponent).lifetime_high == Peak(3.0, 90.0, RECENT)


def test_the_answer_states_the_minimum_also_with_no_peak(
    me: Player, replay: RatingReplay
) -> None:
    assert own(me).minimum_reliability == RELIABLE_FROM
    assert partner_peaks({me.pk})[me.pk].minimum_reliability == RELIABLE_FROM

    rated(me, replay, 4.0)

    assert own(me).minimum_reliability == RELIABLE_FROM
    assert partner_peaks({me.pk})[me.pk].minimum_reliability == RELIABLE_FROM


# Ties go to the earliest match


def test_a_tie_goes_to_the_earliest_match(me: Player, replay: RatingReplay) -> None:
    rated(me, replay, 4.0, reliability=90.0, on=RECENT + ONE_DAY)
    rated(me, replay, 4.0, reliability=80.0, on=RECENT)

    assert singles(me).window_peak == Peak(4.0, 80.0, RECENT)


def test_a_tie_on_one_day_goes_to_the_first_in_order_of_play(
    me: Player, replay: RatingReplay
) -> None:
    for hour, reliability in ((15, 90.0), (9, 80.0)):
        rated(
            me,
            replay,
            4.0,
            reliability=reliability,
            played_at=datetime(2026, 5, 1, hour, tzinfo=UTC),
            played_at_utc_offset=0,
        )
    assert singles(me).lifetime_high.reliability == 80.0
    # A match with no time comes before a timed one.
    rated(me, replay, 4.0, reliability=75.0, sequence=1)
    assert singles(me).lifetime_high.reliability == 75.0
    rated(me, replay, 4.0, reliability=70.0, sequence=0)
    assert singles(me).lifetime_high.reliability == 70.0


def test_a_tie_across_the_window_goes_to_the_older_match(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 4.0, reliability=80.0, on=OLD)
    rated(me, replay, 4.0, reliability=90.0)

    assert singles(me) == FormatPeaks(
        window_peak=Peak(4.0, 90.0, RECENT), lifetime_high=Peak(4.0, 80.0, OLD)
    )


# Which rows count


def test_a_live_updates_row_never_counts(me: Player, replay: RatingReplay) -> None:
    rated(me, replay, 4.0)
    rated(me, None, 5.0, on=RECENT + ONE_DAY)

    assert singles(me).window_peak == singles(me).lifetime_high
    assert singles(me).lifetime_high.rating == 4.0


def test_with_only_a_live_update_there_is_no_peak(me: Player) -> None:
    rated(me, None, 5.0)

    assert own(me) == PeakRatings(
        window_days=365,
        window_start=WINDOW_START,
        minimum_reliability=RELIABLE_FROM,
        replay=None,
        formats={},
    )


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_does_not_count_sets_no_peak(
    me: Player, replay: RatingReplay, status: str
) -> None:
    rated(me, replay, 4.0)
    opponent = PlayerFactory.create()
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [me], Team.B: [opponent]},
        played_on=RECENT,
    )
    make_match_update(match, replay, {me: (5.0, 80.0)}, rating_format=SINGLES)
    assert singles(me).lifetime_high.rating == 5.0

    raw_update(match, status=status)

    assert singles(me).window_peak == singles(me).lifetime_high
    assert singles(me).lifetime_high.rating == 4.0


def test_a_match_held_as_a_possible_duplicate_sets_no_peak(
    me: Player, replay: RatingReplay
) -> None:
    opponent = PlayerFactory.create()
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [me], Team.B: [opponent]},
        played_on=RECENT,
    )
    make_match_update(match, replay, {me: (5.0, 80.0)}, rating_format=SINGLES)
    assert own(me).formats

    other, _ = saved_match(match_format=MatchFormat.SINGLES)
    MatchFlag.objects.create(
        match=match, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=other
    )

    assert own(me).formats == {}


def test_only_the_players_own_values_are_read(me: Player, replay: RatingReplay) -> None:
    partner, one, two = (PlayerFactory.create() for _ in range(3))
    match, _ = saved_match(
        players={Team.A: [partner, me], Team.B: [one, two]}, played_on=RECENT
    )
    make_match_update(
        match,
        replay,
        {partner: (6.0, 90.0), one: (5.5, 80.0), me: (3.25, 60.0), two: (5.0, 70.0)},
        rating_format=DOUBLES,
    )

    assert own(me).formats[DOUBLES].lifetime_high == Peak(3.25, 60.0, RECENT)
    found = partner_peaks({me.pk, partner.pk})
    assert found[me.pk].formats[DOUBLES].lifetime_high == Peak(3.25, 60.0, None)
    assert found[partner.pk].formats[DOUBLES].lifetime_high == Peak(6.0, 90.0, None)


# Rating formats


def _mixed(
    me: Player,
    replay: RatingReplay,
    *,
    category: tuple[float, float] = (4.5, 80.0),
    on: date = RECENT,
) -> list[Player]:
    """A mixed doubles match of ``me``, with its two rows."""
    others: list[Player] = [PlayerFactory.create() for _ in range(3)]
    match, _ = saved_match(
        players={Team.A: [me, others[0]], Team.B: others[1:]},
        played_on=on,
        rating_format=RatingFormat.MIXED_DOUBLES,
    )
    for rating_format, values in (
        (DOUBLES, (4.0, 80.0)),
        (RatingFormat.MIXED_DOUBLES, category),
    ):
        make_match_update(match, replay, {me: values}, rating_format=rating_format)
    return others


def test_each_format_has_its_own_peaks(me: Player, replay: RatingReplay) -> None:
    rated(me, replay, 3.5)
    _mixed(me, replay)

    found = own(me).formats

    assert {key: value.lifetime_high.rating for key, value in found.items()} == {
        SINGLES: 3.5,
        DOUBLES: 4.0,
        RatingFormat.MIXED_DOUBLES: 4.5,
    }


def test_only_the_formats_asked_for_are_read(me: Player, replay: RatingReplay) -> None:
    _mixed(me, replay)

    found = player_peaks(me, me.account, formats=(SINGLES, DOUBLES), today=TODAY)

    assert set(found.formats) == {DOUBLES}


# The date


def test_another_account_gets_a_date_only_on_singles(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 4.0)
    _mixed(me, replay)
    viewer = UserFactory.create()

    found = player_peaks(me, viewer, formats=tuple(RatingFormat), today=TODAY).formats

    assert found[SINGLES].window_peak == Peak(4.0, 80.0, RECENT)
    # A doubles date could name the match's category.
    doubles = Peak(4.0, 80.0, None)
    assert found[DOUBLES] == FormatPeaks(doubles, doubles)
    mixed = Peak(4.5, 80.0, None)
    assert found[RatingFormat.MIXED_DOUBLES] == FormatPeaks(mixed, mixed)


def test_a_hidden_player_takes_away_only_the_date_of_their_match(
    me: Player, replay: RatingReplay
) -> None:
    hidden: Player = PlayerFactory.create()
    rated(me, replay, 4.5, on=OLD, opponent=hidden)
    rated(me, replay, 4.0)
    hidden.account.is_active = False
    hidden.account.save(update_fields=["is_active"])

    found = player_peaks(me, UserFactory.create(), formats=(SINGLES,), today=TODAY)

    assert found.formats[SINGLES] == FormatPeaks(
        window_peak=Peak(4.0, 80.0, RECENT), lifetime_high=Peak(4.5, 80.0, None)
    )
    assert singles(me).lifetime_high.reached_on == OLD


# The replay and the window


def test_the_answer_names_the_replay_behind_the_peaks(me: Player) -> None:
    replay = make_replay(
        as_of=date(2026, 6, 1),
        engine_version="9.9.8",
        config_version="2.0.0",
        config_fingerprint="fedcba9876543211",
        params_version=None,
        spec_version="spec-other",
    )
    rated(me, replay, 4.0)

    assert own(me).replay == PeakReplay(
        as_of=date(2026, 6, 1),
        engine_version="9.9.8",
        config_version="2.0.0",
        config_fingerprint="fedcba9876543211",
        params_version=None,
        spec_version="spec-other",
    )


@override_settings(OPEN_PEAK_RATING_WINDOW_DAYS=10)
def test_the_window_comes_from_the_setting(me: Player, replay: RatingReplay) -> None:
    rated(me, replay, 4.5, on=TODAY - timedelta(days=11))
    rated(me, replay, 4.0, on=TODAY - timedelta(days=10))

    assert own(me).window_days == 10
    assert own(me).window_start == TODAY - timedelta(days=10)
    window_peak = singles(me).window_peak
    assert window_peak is not None
    assert window_peak.rating == 4.0


@override_settings(OPEN_PEAK_RATING_WINDOW_DAYS=36500)
def test_the_longest_window_works(me: Player, replay: RatingReplay) -> None:
    rated(me, replay, 4.5, on=OLD)

    assert singles(me).window_peak == singles(me).lifetime_high


def test_today_is_the_utc_date(me: Player, monkeypatch: pytest.MonkeyPatch) -> None:
    # Already 1 July in UTC, still 30 June in the Americas.
    now = datetime(2026, 7, 1, 0, 30, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)

    found = player_peaks(me, me.account, formats=(SINGLES,))

    assert found.window_start == date(2025, 7, 1)
    assert partner_peaks({me.pk})[me.pk].window_start == date(2025, 7, 1)


# Partners


def test_a_partner_gets_singles_and_doubles_with_no_date(
    me: Player, replay: RatingReplay
) -> None:
    rated(me, replay, 4.25, on=OLD)
    rated(me, replay, 3.5)
    others = _mixed(me, replay)

    found = partner_peaks({me.pk, others[0].pk}, today=TODAY)

    doubles = Peak(4.0, 80.0, None)
    assert found[me.pk].formats == {
        SINGLES: FormatPeaks(Peak(3.5, 80.0, None), Peak(4.25, 80.0, None)),
        DOUBLES: FormatPeaks(doubles, doubles),
    }
    assert found[me.pk].replay == own(me).replay
    # A player with no stored value has an answer with no peak.
    assert found[others[0].pk] == PeakRatings(
        window_days=365,
        window_start=WINDOW_START,
        minimum_reliability=RELIABLE_FROM,
        replay=None,
        formats={},
    )


# One statement


def test_one_query_reads_a_player(
    me: Player, replay: RatingReplay, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    rated(me, replay, 4.0)
    _mixed(me, replay)

    with django_assert_num_queries(1):
        own(me)


def test_one_query_reads_any_number_of_players(
    me: Player, replay: RatingReplay, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    others: list[Player] = [PlayerFactory.create() for _ in range(4)]
    for other in others:
        rated(me, replay, 4.0, opponent=other)

    for players in (set(), {me.pk}, {player.pk for player in [me, *others]}):
        with django_assert_num_queries(1):
            found = partner_peaks(players, today=TODAY)
        assert set(found) == players
