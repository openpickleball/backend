"""Taking samples (#804, ADR 0165: OD15 to OD17, OD21). Made-up data only."""

import logging
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Combine, Reading
from apps.operations.review_queues import QUEUES
from apps.operations.services import take_samples
from apps.operations.tests.registering import make_metric, register
from config import operations
from config.celery import HEARTBEAT_CACHE_KEY

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 2, 30, tzinfo=UTC)
SLOT = datetime(2026, 12, 27, 12, tzinfo=UTC)
SECRET = "made-up secret detail"
LOGGER = "apps.operations.services"
QUEUE_NAMES = tuple(f"{queue.slug}_" for queue in QUEUES)
MATCH_NAMES = (
    *("matches_", "held_matches", "open_disputes", "open_void_disputes"),
    *("oldest_dispute", "oldest_hold", "oldest_void_dispute", "bulk_voids_open"),
)


class MadeUpError(Exception):
    pass


def _fail(now: datetime) -> Iterable[Reading]:
    raise MadeUpError(SECRET)


def _stored() -> set[tuple[str, str, datetime, float]]:
    return set(Sample.objects.values_list("metric", "label", "at", "value"))


def _daily() -> list[tuple[str, date]]:
    return list(DailySample.objects.order_by("day").values_list("metric", "day"))


@pytest.fixture
def working_services(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    sizes = {queue.name: 4 for queue in settings.CELERY_TASK_QUEUES}
    monkeypatch.setattr(operations, "broker_queue_sizes", lambda: sizes)
    cache.set(HEARTBEAT_CACHE_KEY, NOW - timedelta(minutes=2))
    yield
    cache.delete(HEARTBEAT_CACHE_KEY)


@pytest.mark.usefixtures("working_services")
def test_one_sample_is_stored_for_each_registered_series() -> None:
    take_samples(NOW)

    stored = _stored()
    data_stores = {row for row in stored if row[0].startswith(("postgres_", "valkey_"))}
    queues = {row for row in stored if row[0].startswith(QUEUE_NAMES)}
    assert {row[1:] for row in queues} == {("", SLOT, 0)}
    assert len(queues) == 2 * len(QUEUES) + 1
    matches = {row for row in stored if row[0].startswith(MATCH_NAMES)}
    assert {row[3] for row in matches} == {0}
    assert len({row[:2] for row in matches}) == 12
    webhooks = {row for row in stored if "webhook_" in row[0]}
    assert {row[3] for row in webhooks} == {0}
    # What is so now, and the counts of the five whole hours of the last six.
    assert len({row[:2] for row in webhooks}) == 4 + 25
    assert len(webhooks) == 4 + 25 * 5
    assert stored - data_stores - queues - matches - webhooks == {
        *(
            ("queue_length", queue.name, SLOT, 4)
            for queue in settings.CELERY_TASK_QUEUES
        ),
        ("emails_waiting", "", SLOT, 0),
        ("oldest_email_age", "", SLOT, 0),
        ("emails_counted_today", "", SLOT, 0),
        ("worker_heartbeat_age", "", SLOT, 120),
        ("rating_delay", "", SLOT, 0),
        ("replay_requests_waiting", "", SLOT, 0),
        ("unrated_matches", "", SLOT, 0),
        ("oldest_unrated_age", "", SLOT, 0),
        ("engine_snapshot_size", "", SLOT, 0),
        ("data_exports_waiting", "", SLOT, 0),
        ("oldest_data_export_age", "", SLOT, 0),
    }
    # A rate needs a second run, so a first one leaves a gap (OD21).
    assert {name for name, *_ in data_stores} == {
        "postgres_size",
        "postgres_connections",
        "postgres_oldest_transaction",
        "postgres_round_trip",
        "valkey_memory",
        "valkey_round_trip",
    }


@pytest.mark.usefixtures("empty_registry")
def test_od16_a_second_run_changes_nothing() -> None:
    values = iter([1, 2, 3])
    register(make_metric(), read=lambda now: [Reading("made_up", next(values))])

    take_samples(NOW)
    take_samples(NOW + timedelta(minutes=2))
    assert _stored() == {("made_up", "", SLOT, 1)}

    take_samples(NOW + timedelta(minutes=5))
    assert _stored() == {
        ("made_up", "", SLOT, 1),
        ("made_up", "", SLOT + timedelta(minutes=5), 2),
    }


@pytest.mark.usefixtures("empty_registry")
def test_od16_a_sample_stored_meanwhile_by_another_run_stays() -> None:
    metric = make_metric()

    def read(now: datetime) -> Iterable[Reading]:
        Sample.objects.create(metric="made_up", at=SLOT, value=1)
        return [Reading("made_up", 2)]

    register(metric, read=read)
    take_samples(NOW)
    assert _stored() == {("made_up", "", SLOT, 1)}


@pytest.mark.usefixtures("empty_registry")
def test_od16_the_last_second_of_a_day_belongs_to_that_day() -> None:
    register(make_metric())
    register(make_metric("daily", cadence=Cadence.DAY))

    take_samples(datetime(2026, 12, 27, 23, 59, 59, tzinfo=UTC))
    assert _stored() == {("made_up", "", datetime(2026, 12, 27, 23, 55, tzinfo=UTC), 1)}
    assert _daily() == [("daily", date(2026, 12, 27))]

    take_samples(datetime(2026, 12, 28, tzinfo=UTC))
    assert ("made_up", "", datetime(2026, 12, 28, tzinfo=UTC), 1) in _stored()
    assert _daily() == [("daily", date(2026, 12, 27)), ("daily", date(2026, 12, 28))]


@pytest.mark.usefixtures("empty_registry")
def test_od15_an_hourly_metric_is_taken_once_an_hour() -> None:
    register(make_metric(cadence=Cadence.HOUR))

    for minutes in (0, 5, 55, 60):
        take_samples(NOW + timedelta(minutes=minutes))

    assert {row[2] for row in _stored()} == {SLOT, SLOT + timedelta(hours=1)}


@pytest.mark.usefixtures("empty_registry")
def test_od16_weekly_metrics_go_straight_into_the_daily_rows() -> None:
    register(
        make_metric(cadence=Cadence.WEEK), read=lambda now: [Reading("made_up", 7)]
    )

    # A Sunday, then Monday at midnight, then the next Sunday.
    take_samples(NOW)
    take_samples(datetime(2026, 12, 28, tzinfo=UTC))
    take_samples(datetime(2027, 1, 3, 23, 59, 59, tzinfo=UTC))

    assert _stored() == set()
    assert _daily() == [
        ("made_up", date(2026, 12, 21)),
        ("made_up", date(2026, 12, 28)),
    ]
    row = DailySample.objects.latest("day")
    assert (row.minimum, row.average, row.maximum, row.last) == (7, 7, 7, 7)
    assert (row.total, row.samples) == (None, 1)


@pytest.mark.usefixtures("empty_registry")
def test_a_daily_total_keeps_its_total() -> None:
    register(make_metric(cadence=Cadence.DAY, combine=Combine.TOTAL))
    take_samples(NOW)
    assert DailySample.objects.get().total == 1


@pytest.mark.usefixtures("empty_registry")
@pytest.mark.parametrize("cadence", [Cadence.HOUR, Cadence.DAY, Cadence.WEEK])
def test_a_failed_slow_metric_is_tried_again_by_the_next_run(cadence: Cadence) -> None:
    answers = [MadeUpError(SECRET), None]

    def read(now: datetime) -> Iterable[Reading]:
        error = answers.pop(0)
        if error is not None:
            raise error
        return [Reading("made_up", 1)]

    register(make_metric(cadence=cadence), read=read)
    for minutes in (0, 5, 10):
        take_samples(NOW + timedelta(minutes=minutes))

    assert answers == []
    assert Sample.objects.count() + DailySample.objects.count() == 1


@pytest.mark.usefixtures("empty_registry")
def test_od17_a_failing_collector_stands_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    register(make_metric("before"))
    register(make_metric("broken"), make_metric("broken_too"), read=_fail)
    register(make_metric("offline"), read=_fail, database=False)
    register(make_metric("after"))

    with caplog.at_level(logging.INFO, logger="apps.operations"):
        take_samples(NOW)

    assert {row[0] for row in _stored()} == {"before", "after"}
    assert [r.getMessage() for r in caplog.records] == [
        "Operations collector for broken, broken_too failed: MadeUpError",
        "Operations collector for offline failed: MadeUpError",
    ]
    assert all(r.levelname == "WARNING" and r.exc_info is None for r in caplog.records)


@pytest.mark.usefixtures("empty_registry")
def test_od15_a_slow_query_fails_only_its_collector(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(operations, "OPERATIONS_CHECK_TIMEOUT_MS", 50)

    def slow(now: datetime) -> Iterator[Reading]:
        # A generator: its query runs only when the readings are used.
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(2)")
        yield Reading("slow", 1)

    register(make_metric("slow"), read=slow)
    register(make_metric("after"))

    with caplog.at_level(logging.INFO, logger=LOGGER):
        take_samples(NOW)

    assert {row[0] for row in _stored()} == {"after"}
    assert [r.getMessage() for r in caplog.records] == [
        "Operations collector for slow failed: OperationalError"
    ]


@pytest.mark.usefixtures("empty_registry")
@pytest.mark.parametrize("database", [True, False])
def test_the_runs_own_time_limit_stops_the_run(
    database: bool, caplog: pytest.LogCaptureFixture
) -> None:
    def out_of_time(now: datetime) -> Iterable[Reading]:
        raise SoftTimeLimitExceeded

    register(make_metric("before"))
    register(make_metric("slow"), read=out_of_time, database=database)
    register(make_metric("after"))

    with pytest.raises(SoftTimeLimitExceeded):
        take_samples(NOW)

    # What was stored before it stays.
    assert {row[0] for row in _stored()} == {"before"}
    assert caplog.records == []


@pytest.mark.usefixtures("empty_registry")
@pytest.mark.parametrize(
    "bad",
    [
        Reading("other", 1),
        Reading("neighbor", 1),
        Reading("made_up", 1, "player@example.com"),
        Reading("made_up", 1, "a"),
        Reading("made_up", float("nan"), "b"),
        Reading("made_up", float("inf"), "b"),
    ],
    ids=["unknown", "not_its_own", "label", "twice", "nan", "infinite"],
)
def test_one_bad_reading_refuses_the_whole_collector(
    bad: Reading, caplog: pytest.LogCaptureFixture
) -> None:
    register(make_metric("neighbor"))
    register(
        make_metric(labels=("a", "b")),
        read=lambda now: [Reading("made_up", 1, "a"), bad],
    )

    with caplog.at_level(logging.INFO, logger=LOGGER):
        take_samples(NOW)

    assert _stored() == {("neighbor", "", SLOT, 1)}
    [line] = caplog.records
    assert line.getMessage().startswith("Operations collector for made_up failed: ")
    assert "@" not in line.getMessage()


@pytest.mark.usefixtures("empty_registry")
def test_od21_a_zero_is_stored_but_not_in_a_ranking() -> None:
    def read(now: datetime) -> Iterable[Reading]:
        return [
            Reading(name, value, label)
            for name in ("made_up", "ranked")
            for label, value in (("a", 0), ("b", 3))
        ]

    labels = ("a", "b")
    register(
        make_metric(labels=labels),
        make_metric("ranked", labels=labels, ranking=True),
        read=read,
    )
    take_samples(NOW)

    assert _stored() == {
        ("made_up", "a", SLOT, 0),
        ("made_up", "b", SLOT, 3),
        ("ranked", "b", SLOT, 3),
    }


@pytest.mark.usefixtures("empty_registry")
def test_od21_a_missing_reading_stays_a_gap() -> None:
    register(
        make_metric(labels=("a", "b")), read=lambda now: [Reading("made_up", 0, "a")]
    )
    take_samples(NOW)
    assert _stored() == {("made_up", "a", SLOT, 0)}


@pytest.mark.usefixtures("empty_registry")
def test_a_collector_without_the_database_gets_no_transaction() -> None:
    seen: dict[str, int] = {}

    def note(name: str) -> registry.Read:
        def read(now: datetime) -> Iterable[Reading]:
            seen[name] = len(connection.savepoint_ids)
            return []

        return read

    register(make_metric("with_database"), read=note("with_database"))
    register(make_metric("without"), read=note("without"), database=False)
    outside = len(connection.savepoint_ids)
    take_samples(NOW)

    assert seen == {"with_database": outside + 1, "without": outside}


def _query_count(now: datetime) -> int:
    with CaptureQueriesContext(
        connection,
    ) as queries:
        take_samples(now)
    return len(queries)


@pytest.mark.usefixtures("empty_registry")
def test_the_number_of_queries_does_not_grow_with_the_metrics() -> None:
    register(make_metric("one"))
    register(make_metric("one_hourly", cadence=Cadence.HOUR))
    few = _query_count(NOW)

    registry._collectors.clear()
    many = tuple(f"label{n}" for n in range(40))
    register(*(make_metric(f"many{n}", labels=many) for n in range(5)))
    register(
        *(
            make_metric(f"hourly{n}", labels=many, cadence=Cadence.HOUR)
            for n in range(5)
        )
    )
    assert _query_count(NOW) == few
    assert Sample.objects.count() == 402

    # When nothing is due, a run is one query for the table.
    assert _query_count(NOW + timedelta(minutes=1)) == 1


@pytest.mark.usefixtures("empty_registry")
def test_the_time_now_is_used_when_none_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    register(make_metric())
    take_samples()
    assert _stored() == {("made_up", "", SLOT, 1)}
