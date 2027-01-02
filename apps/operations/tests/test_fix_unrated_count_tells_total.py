"""The number of unrated matches never stands for the number of counted ones
(#812, ADR 0165: OD21, OD26).

All staff see the unrated matches, and only ``matches.view_match`` the total of
counted matches. While nothing is rated under the loaded parameters, the two are
one number. So no count is stored then: a gap, with the age of the oldest match
and the size of the snapshot beside it. Made-up data only.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.cache import cache
from django.db import connection

from apps.accounts.tests.factories import UserFactory
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, Team
from apps.matches.tests.factories import raw_update
from apps.operations import rating_health
from apps.operations.collectors import read_unrated_matches
from apps.operations.dashboard import View
from apps.operations.models import Sample
from apps.operations.services import TimeRange
from apps.players.models import GenderDivision
from apps.ratings.models import EngineSnapshot
from apps.ratings.services import recompute_ratings, update_ratings_for_match
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 11, 12, 3, tzinfo=UTC)
HOUR = timedelta(hours=1)
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _match(day: int, hours_ago: int) -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=date(2026, 3, day),
    )
    raw_update(match, created_at=NOW - timedelta(hours=hours_ago))
    return match


def _stored(at: datetime = NOW) -> dict[str, float]:
    return {reading.metric: reading.value for reading in read_unrated_matches(at)}


def _change_the_parameters() -> None:
    """The stored ratings and the snapshot now belong to an older parameter
    set, as after an engine upgrade."""
    with connection.cursor() as cursor:
        for table in ("ratings_enginesnapshot", "ratings_ratingstate"):
            cursor.execute(f"UPDATE {table} SET parameter_fingerprint = 'made-up'")  # noqa: S608 - names from this test


def test_no_count_without_a_snapshot() -> None:
    _match(1, hours_ago=3)
    _match(2, hours_ago=2)

    stored = _stored()

    assert "unrated_matches" not in stored
    assert stored["oldest_unrated_age"] == 3 * 3600
    assert stored["engine_snapshot_size"] == 0


def test_no_count_with_an_empty_snapshot() -> None:
    rated = _match(1, hours_ago=3)
    update_ratings_for_match(rated.pk)
    row = EngineSnapshot.objects.get()
    row.snapshot = {}
    row.save()

    stored = _stored()

    assert "unrated_matches" not in stored
    assert stored["oldest_unrated_age"] == 3 * 3600


def test_no_count_after_a_change_of_the_parameters() -> None:
    _match(1, hours_ago=3)
    recompute_ratings()
    _change_the_parameters()

    assert set(_stored()) == {"oldest_unrated_age", "engine_snapshot_size"}


def test_no_count_while_a_live_update_has_filled_only_a_part() -> None:
    """The first match between new players starts a snapshot under the new
    parameters. The count is then the total less one."""
    _match(1, hours_ago=5)
    _match(2, hours_ago=4)
    recompute_ratings()
    _change_the_parameters()
    newcomers = _match(3, hours_ago=1)
    assert update_ratings_for_match(newcomers.pk) == "updated"

    stored = _stored()

    assert "unrated_matches" not in stored
    assert stored["oldest_unrated_age"] == 5 * 3600


def test_a_recompute_ends_the_gap() -> None:
    _match(1, hours_ago=5)
    recompute_ratings()
    _change_the_parameters()
    assert "unrated_matches" not in _stored()

    recompute_ratings()
    assert _stored(NOW + HOUR)["unrated_matches"] == 0

    _match(4, hours_ago=0)
    assert _stored(NOW + 2 * HOUR)["unrated_matches"] == 1


def test_od21_with_no_counted_match_the_count_is_zero() -> None:
    assert _stored()["unrated_matches"] == 0


def _fact() -> str:
    staff = UserFactory.create(is_staff=True, mfa=True)
    return rating_health.unrated_text(View(staff, TimeRange.DAY, now=NOW))


def _sample(metric: str, value: float, hour: int) -> None:
    Sample.objects.create(
        metric=metric, value=value, at=datetime(2026, 3, 11, hour, tzinfo=UTC)
    )


@pytest.mark.parametrize("old_count", [True, False])
def test_the_page_says_that_the_matches_wait_and_never_an_older_count(
    old_count: bool,
) -> None:
    if old_count:
        _sample("unrated_matches", 7, 11)
        _sample("oldest_unrated_age", 60, 11)
    _sample("oldest_unrated_age", 7200, 12)

    assert _fact() == (
        "not counted, because no match is rated yet or they wait for the replay "
        "under the new parameters. The oldest was recorded 2\xa0hours before (read "
        "in the hour from 12:00 UTC)"
    )


def test_the_page_shows_a_count_of_the_same_hour_as_the_age() -> None:
    _sample("unrated_matches", 7, 12)
    _sample("oldest_unrated_age", 7200, 12)

    assert _fact() == (
        "7, the oldest recorded 2\xa0hours before (read in the hour from 12:00 UTC)"
    )
