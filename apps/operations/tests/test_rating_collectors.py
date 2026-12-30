"""What OPEN samples about the ratings (#812, ADR 0165: OD3, OD6, OD8, OD9,
OD19, OD21 to OD23, OD26). Made-up data only."""

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    OFFICIAL_RATING_FORMATS,
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import raw_update
from apps.operations import registry, services
from apps.operations.models import DailySample, Sample
from apps.operations.registry import ALL_STAFF, Cadence, Combine, Reading
from apps.players.models import GenderDivision
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import (
    EngineSnapshot,
    LiveUpdateRefusal,
    RatingReplayRequest,
    ReplayReason,
)
from apps.ratings.services import (
    recompute_ratings,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_state
from config import counters, operations, task_counters
from config.task_counters import WAIT_LABELS
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 11, 12, 3, tzinfo=UTC)
HOUR = timedelta(hours=1)
START = datetime(2026, 3, 11, 11, 0, tzinfo=UTC)
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}
UNRATED = ("unrated_matches", "oldest_unrated_age", "engine_snapshot_size")


def _collector(name: str) -> registry.Collector:
    [found] = [
        one
        for one in registry.collectors()
        if name in {metric.name for metric in one.metrics}
    ]
    return found


def _read(name: str, at: datetime = NOW) -> dict[tuple[str, str], float]:
    return {(r.metric, r.label): r.value for r in _collector(name).read(at)}


def _value(name: str, at: datetime = NOW) -> float:
    return _read(name, at)[name, ""]


def _match(**kwargs: Any) -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        **kwargs,
    )
    return match


def _recorded(match: Match, age: timedelta) -> None:
    raw_update(match, created_at=NOW - age)


# Who sees what, how often (OD8, OD26)


@pytest.mark.parametrize(
    ("name", "cadence", "combine", "finished", "seen_by"),
    [
        ("rating_delay", Cadence.FIVE_MINUTES, Combine.HIGHEST, False, ALL_STAFF),
        ("rating_waits", Cadence.HOUR, Combine.TOTAL, True, ALL_STAFF),
        (
            "live_updates_refused",
            Cadence.DAY,
            Combine.TOTAL,
            True,
            "matches.view_match",
        ),
        ("replay_requests_waiting", Cadence.HOUR, Combine.HIGHEST, False, ALL_STAFF),
        ("unrated_matches", Cadence.HOUR, Combine.HIGHEST, False, ALL_STAFF),
        ("oldest_unrated_age", Cadence.HOUR, Combine.HIGHEST, False, ALL_STAFF),
        ("engine_snapshot_size", Cadence.HOUR, Combine.LAST, False, ALL_STAFF),
        ("provisional_ratings", Cadence.DAY, Combine.LAST, False, ALL_STAFF),
        ("settled_ratings", Cadence.DAY, Combine.LAST, False, "players.view_player"),
        ("counted_matches", Cadence.DAY, Combine.LAST, False, "matches.view_match"),
        ("players_total", Cadence.WEEK, Combine.LAST, False, "players.view_player"),
    ],
)
def test_od8_od26_each_metric_has_its_cadence_and_its_viewers(
    name: str, cadence: Cadence, combine: Combine, finished: bool, seen_by: str
) -> None:
    metric = registry.get_metric(name)

    assert (metric.cadence, metric.combine, metric.finished, metric.seen_by) == (
        cadence,
        combine,
        finished,
        seen_by,
    )


# Ratings that are late


def test_the_delay_is_the_age_of_the_oldest_change_not_in_the_ratings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("apps.ratings.freshness.timezone.now", lambda: NOW)
    assert _value("rating_delay") == 0

    request = RatingReplayRequest.objects.create(
        earliest_date=date(2026, 3, 1), reason=ReplayReason.VOID
    )
    RatingReplayRequest.objects.filter(pk=request.pk).update(
        created_at=NOW - timedelta(seconds=90)
    )

    assert _value("rating_delay") == 90


# The unrated matches


def test_counted_matches_that_the_snapshot_has_not_considered_are_unrated() -> None:
    rated = _match(played_on=date(2026, 3, 1))
    assert update_ratings_for_match(rated.pk).value == "updated"
    waiting = _match(played_on=date(2026, 3, 2))
    newer = _match(played_on=date(2026, 3, 3))
    voided = _match(status=MatchStatus.VOIDED, played_on=date(2026, 3, 4))
    disputed = _match(status=MatchStatus.DISPUTED, played_on=date(2026, 3, 4))
    held, other = (_match(played_on=date(2026, 3, 5)) for _ in range(2))
    MatchFlag.objects.create(
        match=held, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=other
    )
    for match in (rated, voided, disputed, held, other):
        _recorded(match, timedelta(days=9))
    _recorded(waiting, timedelta(hours=5))
    _recorded(newer, timedelta(hours=1))

    found = _read("unrated_matches")

    assert found["unrated_matches", ""] == 2
    assert found["oldest_unrated_age", ""] == 5 * 3600


def test_a_match_that_the_engine_refused_in_a_replay_is_not_unrated() -> None:
    """The engine considered it, and reserved its id."""
    _match(played_on=date(2026, 3, 1))
    recompute_ratings()
    row = EngineSnapshot.objects.get()
    refused = _match(played_on=date(2026, 3, 2))
    row.snapshot["reserved_match_ids"] = [str(refused.public_code)]
    row.save()

    found = _read("unrated_matches")

    assert found["unrated_matches", ""] == found["oldest_unrated_age", ""] == 0


def test_the_snapshot_size_comes_from_the_bytes_of_its_text() -> None:
    _match(played_on=date(2026, 3, 1))
    recompute_ratings()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT octet_length(snapshot::text) FROM ratings_enginesnapshot"
        )
        [size] = cursor.fetchone()

    assert operations.unrated_matches().snapshot_bytes == size > 100
    # Stored rounded up, because the exact size counts players (OD8).
    assert _read("unrated_matches")["engine_snapshot_size", ""] == 100_000


def test_without_a_row_for_the_loaded_config_every_counted_match_waits() -> None:
    _recorded(_match(played_on=date(2026, 3, 1)), timedelta(hours=2))
    recompute_ratings()
    raw = EngineSnapshot.objects.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE ratings_enginesnapshot SET parameter_fingerprint = 'other' "
            "WHERE id = %s",
            [raw.pk],
        )

    # No count: it would tell the total of counted matches (OD26).
    assert _read("unrated_matches") == {
        ("oldest_unrated_age", ""): 2 * 3600,
        ("engine_snapshot_size", ""): 0,
    }


def test_od21_nothing_unrated_is_zero_and_not_a_gap() -> None:
    assert _read("unrated_matches") == {(name, ""): 0 for name in UNRATED}


def _snapshot_reads(run: Callable[[], object]) -> int:
    with CaptureQueriesContext(connection) as queries:
        run()
    return sum(
        '"ratings_enginesnapshot"."snapshot"' in query["sql"] for query in queries
    )


def test_od19_the_snapshot_is_loaded_once_an_hour() -> None:
    _match(played_on=date(2026, 3, 1))
    recompute_ratings()

    assert _snapshot_reads(lambda: _read("unrated_matches")) == 1
    assert _snapshot_reads(lambda: _read("unrated_matches", NOW + 50 * _MINUTE)) == 0
    assert _read("unrated_matches", NOW + 50 * _MINUTE) == {}
    # The next hour, though it is not a whole hour later.
    assert _snapshot_reads(lambda: _read("unrated_matches", NOW + 57 * _MINUTE)) == 1


_MINUTE = timedelta(minutes=1)


@pytest.mark.usefixtures("empty_registry_but_unrated")
def test_od19_a_failed_read_is_not_repeated_until_the_next_hour(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    def fail() -> None:
        calls.append(1)
        raise RuntimeError("made-up text of an error")

    monkeypatch.setattr(operations, "unrated_matches", fail)

    for minutes in (0, 5, 10, 55):
        services.take_samples(NOW + minutes * _MINUTE)
    assert len(calls) == 1
    services.take_samples(NOW + HOUR)

    assert len(calls) == 2
    assert not Sample.objects.exists()
    assert "made-up text" not in caplog.text


@pytest.mark.usefixtures("empty_registry_but_unrated")
def test_od19_a_cache_that_is_down_means_no_load(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def down(*args: object, **kwargs: object) -> bool:
        raise ConnectionError("made-up host and port")

    monkeypatch.setattr(cache, "add", down)

    with caplog.at_level(logging.WARNING):
        assert _snapshot_reads(lambda: services.take_samples(NOW)) == 0

    assert not Sample.objects.exists()
    assert "made-up host" not in caplog.text


@pytest.fixture
def empty_registry_but_unrated(empty_registry: None) -> None:
    """Only the collector of the unrated matches is registered."""
    from apps.operations.collectors import (
        ENGINE_SNAPSHOT_SIZE,
        OLDEST_UNRATED_AGE,
        UNRATED_MATCHES,
        read_unrated_matches,
    )

    registry.collector(
        UNRATED_MATCHES, OLDEST_UNRATED_AGE, ENGINE_SNAPSHOT_SIZE, database=False
    )(read_unrated_matches)


# Refusals and requests


def test_refusals_of_one_finished_utc_day_are_counted() -> None:
    day = datetime(2026, 3, 10, tzinfo=UTC)
    _match(played_on=date(2026, 3, 1))
    recompute_ratings()
    row = EngineSnapshot.objects.get()
    for at in (
        day - _MINUTE,
        day,
        day + 24 * HOUR - _MINUTE,
        day + 24 * HOUR,
    ):
        LiveUpdateRefusal.objects.create(
            snapshot=row, match=_match(played_on=date(2026, 3, 2)), created_at=at
        )

    assert _value("live_updates_refused", day) == 2
    assert _value("live_updates_refused", day - 48 * HOUR) == 0


def test_replay_requests_are_one_total() -> None:
    assert _value("replay_requests_waiting") == 0
    for reason in (ReplayReason.VOID, ReplayReason.LATE, ReplayReason.LATE):
        RatingReplayRequest.objects.create(
            earliest_date=date(2026, 3, 1), reason=reason
        )

    assert _read("replay_requests_waiting") == {("replay_requests_waiting", ""): 3}


# The waits


def _window(minutes: int, counts: dict[str, int]) -> None:
    at = (START + timedelta(minutes=minutes)).timestamp()
    counters.write(
        [
            ("HINCRBY", counters.window_key("worker", at), name, count)
            for name, count in counts.items()
        ]
    )


def test_the_waits_of_an_hour_are_added_up_by_range(
    counter_store: CounterStore,
) -> None:
    _window(0, {"ticks": 150, "rating_wait:to_5000ms": 2})
    _window(25, {"ticks": 150, "rating_wait:to_5000ms": 1, "rating_wait:to_60000ms": 4})
    # The next hour.
    _window(60, {"ticks": 150, "rating_wait:to_5000ms": 9})

    found = _read("rating_waits", START)

    assert found == {
        ("rating_waits", label): {"to_5000ms": 3, "to_60000ms": 4}.get(label, 0)
        for label in WAIT_LABELS
    }


def test_od23_an_hour_that_nothing_was_counted_in_is_a_gap(
    counter_store: CounterStore,
) -> None:
    assert _read("rating_waits", START) == {}


def test_od23_a_quiet_hour_is_zero(counter_store: CounterStore) -> None:
    _window(5, {"ticks": 150})

    found = _read("rating_waits", START)

    assert len(found) == len(task_counters.WAIT_LABELS)
    assert set(found.values()) == {0}


# Totals


def test_od6_the_labels_are_the_two_official_ratings() -> None:
    for name in ("provisional_ratings", "settled_ratings"):
        assert set(registry.get_metric(name).labels) == OFFICIAL_RATING_FORMATS


def test_provisional_and_settled_ratings_are_counted_in_singles_and_doubles() -> None:
    settled = {
        "calculated_as_of": date(2026, 3, 31),
        "live_updates_since_recalculation": 0,
    }
    for rating_format, values in (
        (RatingFormat.SINGLES, {}),
        (RatingFormat.SINGLES, settled | {"live_updates_since_recalculation": 1}),
        (RatingFormat.SINGLES, settled),
        (RatingFormat.DOUBLES, settled),
        (RatingFormat.DOUBLES, settled),
        (RatingFormat.DOUBLES_MEN, {}),
        (RatingFormat.MIXED_DOUBLES, settled),
    ):
        make_state(PlayerFactory.create(), rating_format=rating_format, **values)

    with CaptureQueriesContext(connection) as queries:
        found = _read("settled_ratings")

    assert len(queries) == 1
    assert found == {
        ("provisional_ratings", "singles"): 2,
        ("provisional_ratings", "doubles"): 0,
        ("settled_ratings", "singles"): 1,
        ("settled_ratings", "doubles"): 2,
    }


def test_od21_no_rating_yet_is_zero_for_each_format() -> None:
    found = _read("settled_ratings")

    assert len(found) == 4
    assert set(found.values()) == {0}


def test_players_and_counted_matches_are_totals() -> None:
    _match(played_on=date(2026, 3, 1))
    _match(played_on=date(2026, 3, 1), status=MatchStatus.VOIDED)

    # Its collector also reads the split by source (test_match_collectors.py).
    assert _value("counted_matches") == 1
    assert _read("players_total") == {("players_total", ""): 4}


# All of them


def test_every_metric_of_the_ratings_is_stored(counter_store: CounterStore) -> None:
    _match(played_on=date(2026, 3, 1))
    RatingReplayRequest.objects.create(
        earliest_date=date(2026, 3, 1), reason=ReplayReason.VOID
    )
    replay_ratings(as_of=date(2026, 3, 31))
    _window(5, {"ticks": 150})

    services.take_samples(NOW)

    sampled = set(Sample.objects.values_list("metric", flat=True))
    daily = set(DailySample.objects.values_list("metric", flat=True))
    assert {
        "rating_delay",
        "rating_waits",
        "replay_requests_waiting",
        *UNRATED,
    } <= sampled
    assert {
        "live_updates_refused",
        "provisional_ratings",
        "settled_ratings",
        "counted_matches",
        "players_total",
    } <= daily


def test_a_reading_names_only_its_own_metrics() -> None:
    for name in ("unrated_matches", "settled_ratings"):
        own = {metric.name for metric in _collector(name).metrics}
        readings: list[Reading] = list(_collector(name).read(NOW))
        assert {reading.metric for reading in readings} == own
