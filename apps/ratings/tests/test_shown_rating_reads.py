"""Every read of a stored rating sends the shown one (#863, ADR 0170).

Each row's own parameter set decides, never the setting: a ``v1`` row below
2.5 is sent as stored, and a ``v2`` one through the engine's function. The
expected values are the engine's. ``test_shown_rating_surface.py`` calls every
operation with ratings from the real engine. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date
from typing import Any

import open_engine
import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import OfficialRatingFormat, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind, RatingHistory
from apps.ratings.peaks import player_peaks
from apps.ratings.rankings import ranking_page
from apps.ratings.schemas import (
    ClubRankingQuery,
    RankingEntryOut,
    club_ranking_out,
    partner_peak_ratings_out,
    player_peak_ratings_out,
    rating_out,
    stored_rating_out,
)
from apps.ratings.stats import player_stats
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import (
    make_history,
    make_match_update,
    make_replay,
    make_state,
)

pytestmark = pytest.mark.django_db

SINGLES, DOUBLES = RatingFormat.SINGLES, RatingFormat.DOUBLES
REAL = 1.4
SHOWN = open_engine.shown_rating(REAL)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def me() -> Player:
    player: Player = PlayerFactory.create()
    return player


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def test_the_shown_rating_here_is_above_2() -> None:
    assert SHOWN > 2.0 > REAL


def test_a_current_rating_goes_by_its_own_set(me: Player) -> None:
    later = make_state(me, rating=REAL, params_version="v2")
    old = make_state(me, rating=2.3, rating_format=SINGLES, params_version="v1")
    assert rating_out(later, own=True).rating == SHOWN
    assert rating_out(old, own=True).rating == 2.3


def test_a_row_of_the_old_set_is_as_stored_after_the_switch(
    me: Player, settings: Any
) -> None:
    settings.OPEN_ENGINE_PARAMETER_SET = "v2"
    state = make_state(me, rating=2.3, params_version="v1")
    assert rating_out(state, own=True).rating == 2.3


def _history(me: Player) -> None:
    """Oldest first: a replay of the old set, then of the new, then a match."""
    make_history(me, rating=2.1, rating_format=SINGLES, params_version="v1")
    make_history(me, rating=1.8, rating_format=SINGLES, params_version="v2")
    match, _ = saved_match(
        match_format="singles",
        players={Team.A: [me], Team.B: [PlayerFactory.create()]},
    )
    make_history(
        me,
        rating=1.81,
        rating_format=SINGLES,
        params_version="v2",
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        delta=0.00978,
    )


@pytest.mark.parametrize("own", [True, False])
def test_the_history_shows_each_row_by_its_own_set(me: Player, own: bool) -> None:
    _history(me)
    viewer = me.account if own else UserFactory.create()
    path = f"/api/v1/players/{me.public_code}/rating-history"
    items = signed_in(viewer).get(path).json()["items"]
    assert [(item["rating"], item["delta"]) for item in items] == [
        (open_engine.shown_rating(1.81), 0.01),
        (open_engine.shown_rating(1.8), None),
        (2.1, None),
    ]


def _update(me: Player, played_on: date, rating: float, params: str | None) -> None:
    match, _ = saved_match(
        match_format="singles",
        played_on=played_on,
        players={Team.A: [me], Team.B: [PlayerFactory.create()]},
    )
    make_match_update(
        match,
        make_replay(params_version=params),
        {me: (rating, 70.0)},
        rating_format=SINGLES,
    )


@pytest.mark.parametrize(
    ("params_version", "expected"),
    [
        ("v1", [1.42, 1.4]),
        ("v2", [open_engine.shown_rating(1.42), open_engine.shown_rating(1.4)]),
        (None, [open_engine.shown_rating(1.42), open_engine.shown_rating(1.4)]),
    ],
)
def test_a_peak_is_picked_by_the_real_rating_and_sent_shown(
    me: Player, params_version: str | None, expected: list[float]
) -> None:
    today = date(2026, 6, 1)
    _update(me, date(2020, 1, 1), 1.42, params_version)
    _update(me, date(2026, 5, 1), 1.3, params_version)
    _update(me, date(2026, 5, 2), 1.4, params_version)
    found = player_peaks(me, me.account, formats=[SINGLES], today=today)

    for answer in (
        player_peak_ratings_out("code", found).peaks[SINGLES],
        partner_peak_ratings_out(found).peaks[SINGLES],
    ):
        assert answer.window_peak is not None
        assert [answer.lifetime_high.rating, answer.window_peak.rating] == expected
    own = player_peak_ratings_out("code", found).peaks[SINGLES].window_peak
    assert own is not None
    assert own.reached_on == date(2026, 5, 2)


def _ranked() -> list[RankingEntryOut]:
    page = ranking_page(DOUBLES, None, offset=0, limit=10, depth=10, minimum=1)
    return club_ranking_out(
        ClubRankingQuery(
            rating_format=OfficialRatingFormat.DOUBLES, limit=None, offset=0
        ),
        page,
    ).entries


def test_a_ranking_orders_by_the_real_rating_and_sends_the_shown_one(
    django_assert_num_queries: Any,
) -> None:
    # Two real ratings that look the same at two decimals.
    ratings = [0.4, 0.3, 3.2]
    for rating in ratings:
        make_state(
            PlayerFactory.create(),
            rating=rating,
            established=True,
            reliability=70.0,
            params_version="v2",
        )
    # The newest replay's date and the page: no query for each row's set.
    with django_assert_num_queries(2):
        entries = _ranked()
    assert [entry.rank for entry in entries] == [1, 2, 3]
    assert [entry.rating for entry in entries] == [
        open_engine.shown_rating(rating) for rating in (3.2, 0.4, 0.3)
    ]


def test_a_recap_shows_a_stored_row_by_its_own_set(me: Player) -> None:
    later = make_history(me, rating=REAL, params_version="v2")
    old = make_history(me, rating=2.3, params_version="v1")
    assert stored_rating_out(later).rating == SHOWN
    assert stored_rating_out(old).rating == 2.3


def test_an_average_is_taken_over_the_shown_ratings(me: Player) -> None:
    partner, one, two = PlayerFactory.create_batch(3)
    saved_match(
        players={Team.A: [me, partner], Team.B: [one, two]},
        rating_format=RatingFormat.MIXED_DOUBLES,
    )
    # The two opponents' ratings are of different sets.
    for rating_format in (DOUBLES, RatingFormat.MIXED_DOUBLES):
        for player, rating, params in (
            (partner, 1.2, "v2"),
            (one, 1.4, "v2"),
            (two, 2.3, "v1"),
        ):
            make_state(
                player,
                rating=rating,
                rating_format=rating_format,
                params_version=params,
            )
    stats = player_stats(me, me.account)
    for rating_format in (DOUBLES, RatingFormat.MIXED_DOUBLES):
        found = stats[rating_format]
        assert found.average_partner_rating == open_engine.shown_rating(1.2)
        assert found.average_opponent_rating == pytest.approx((SHOWN + 2.3) / 2)


def test_no_stored_row_changes(me: Player) -> None:
    _history(me)
    assert list(
        RatingHistory.objects.order_by("pk").values_list("rating", flat=True)
    ) == [2.1, 1.8, 1.81]
