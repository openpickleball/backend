"""What the first collectors read (#804). Made-up data only."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.emails.models import QueuedEmail
from apps.operations import registry
from apps.operations.registry import Reading
from config import counters, data_stores, operations, task_counters
from config.celery import HEARTBEAT_CACHE_KEY
from config.tests.counter_store import CounterStore
from config.tests.valkey_info import VALKEY_INFO

NOW = timezone.now()


def _read(name: str, now: datetime = NOW) -> list[Reading]:
    [collector] = [
        c for c in registry.collectors() if name in {m.name for m in c.metrics}
    ]
    return list(collector.read(now))


def _email(age: timedelta) -> None:
    email = QueuedEmail.objects.create(
        subject="Made up", body="Made up", to="made-up@example.com"
    )
    QueuedEmail.objects.filter(pk=email.pk).update(created_at=NOW - age)


def test_queue_lengths_have_one_reading_for_each_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sizes = {queue.name: n for n, queue in enumerate(settings.CELERY_TASK_QUEUES)}
    monkeypatch.setattr(operations, "broker_queue_sizes", lambda: sizes)

    assert _read("queue_length") == [
        Reading("queue_length", n, name) for name, n in sizes.items()
    ]


@pytest.mark.django_db
def test_waiting_emails_are_counted_with_the_oldest_age() -> None:
    _email(timedelta(seconds=30))
    _email(timedelta(seconds=90))

    assert _read("emails_waiting") == [
        Reading("emails_waiting", 2),
        Reading("oldest_email_age", 90),
    ]


@pytest.mark.django_db
def test_an_empty_outbox_is_zero_and_not_a_gap() -> None:
    assert _read("emails_waiting") == [
        Reading("emails_waiting", 0),
        Reading("oldest_email_age", 0),
    ]


@pytest.mark.django_db
def test_an_email_queued_during_the_run_has_no_negative_age() -> None:
    _email(timedelta(seconds=-5))
    assert Reading("oldest_email_age", 0) in _read("oldest_email_age")


@pytest.mark.parametrize(("age", "expected"), [(120, 120), (-5, 0)])
def test_the_heartbeat_age(age: int, expected: int) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, NOW - timedelta(seconds=age))
    assert _read("worker_heartbeat_age") == [Reading("worker_heartbeat_age", expected)]


def test_od21_no_stored_heartbeat_is_a_gap() -> None:
    cache.delete(HEARTBEAT_CACHE_KEY)
    assert _read("worker_heartbeat_age") == []


def test_no_transaction_is_open_while_another_service_answers() -> None:
    database: dict[str, Any] = {
        metric.name: collector.database
        for collector in registry.collectors()
        for metric in collector.metrics
    }
    assert database["queue_length"] is False
    assert database["worker_heartbeat_age"] is False
    assert database["emails_waiting"] is True
    assert database["worker_busy"] is False
    assert database["tasks_ended"] is False
    # Postgres's own counters too: the collector then waits for the cache.
    assert database["postgres_transactions"] is False
    assert database["valkey_memory"] is False
    assert database["valkey_round_trip"] is False
    assert database["postgres_connections"] is True
    assert database["postgres_size"] is True


# The task counters (#807)

HOUR = datetime(2026, 3, 9, 11, tzinfo=UTC)
PING = "config.ping"
REPLAY = "apps.ratings.tasks.replay_ratings"


def _window(store: CounterStore, minutes: int, **counts: int) -> None:
    at = (HOUR + timedelta(minutes=minutes)).timestamp()
    store.hashes[counters.window_key("worker", at)] = {
        name.replace("__", ":"): str(count) for name, count in counts.items()
    }


def test_how_busy_the_worker_was_in_five_minutes(counter_store: CounterStore) -> None:
    _window(counter_store, 5, ticks=150, busy=30)

    assert _read("worker_busy", HOUR + timedelta(minutes=5)) == [
        Reading("worker_busy", 20)
    ]


@pytest.mark.parametrize("counts", [{}, {"started:config.ping": 1}])
def test_od23_a_window_without_a_mark_is_a_gap(
    counter_store: CounterStore, counts: dict[str, int]
) -> None:
    _window(counter_store, 5, **counts)

    assert _read("worker_busy", HOUR + timedelta(minutes=5)) == []


def _values(readings: list[Reading], metric: str) -> dict[str, float]:
    return {r.label: r.value for r in readings if r.metric == metric and r.value}


def test_od23_an_hour_adds_up_the_windows_it_has(counter_store: CounterStore) -> None:
    _window(
        counter_store,
        0,
        ticks=1,
        busy=1,
        **{
            f"started:{PING}": 3,
            f"succeeded:{PING}": 2,
            f"failed:{PING}": 1,
            f"ms:{PING}": 1500,
        },
    )
    _window(
        counter_store,
        55,
        **{
            f"started:{REPLAY}": 1,
            f"retried:{REPLAY}": 1,
            f"unfinished:{REPLAY}": 2,
            f"succeeded:{PING}": 1,
            f"ms:{PING}": 500,
        },
    )
    # The next hour.
    _window(counter_store, 60, **{f"started:{PING}": 100})

    readings = _read("tasks_ended", HOUR)

    assert [(r.label, r.value) for r in readings if r.metric == "tasks_ended"] == [
        ("succeeded", 3),
        ("failed", 1),
        ("retried", 1),
        ("unfinished", 2),
    ]
    assert _values(readings, "task_starts") == {PING: 3, REPLAY: 1}
    assert _values(readings, "task_successes") == {PING: 3}
    assert _values(readings, "task_failures") == {PING: 1}
    assert _values(readings, "task_retries") == {REPLAY: 1}
    assert _values(readings, "task_unfinished") == {REPLAY: 2}
    assert _values(readings, "task_seconds") == {PING: 2}


def test_od21_a_quiet_hour_is_zero_and_an_hour_without_a_key_is_a_gap(
    counter_store: CounterStore,
) -> None:
    assert _read("tasks_ended", HOUR) == []

    _window(counter_store, 30, ticks=150, busy=0)

    ended = [r for r in _read("tasks_ended", HOUR) if r.metric == "tasks_ended"]
    assert [r.value for r in ended] == [0, 0, 0, 0]


def test_od2_a_name_in_valkey_that_is_not_listed_is_not_read(
    counter_store: CounterStore,
) -> None:
    _window(counter_store, 0, **{"started:made.up": 5, "made up": 1})

    readings = _read("tasks_ended", HOUR)

    assert {r.label for r in readings if r.metric == "task_starts"} == set(
        task_counters.LABELS
    )
    assert _values(readings, "task_starts") == {}


# The data stores (#809)

STEP = timedelta(minutes=5)
RESET = datetime(2026, 1, 2, tzinfo=UTC)
SESSIONS = data_stores.PostgresSessions(
    total=12,
    active=2,
    idle=5,
    idle_in_transaction=1,
    hidden=3,
    oldest_transaction=4.5,
    limit=22,
)


def test_the_connections_by_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data_stores, "postgres_sessions", lambda: SESSIONS)

    readings = _read("postgres_connections")

    assert readings == [
        Reading("postgres_connections", 12, "total"),
        Reading("postgres_connections", 2, "active"),
        Reading("postgres_connections", 5, "idle"),
        Reading("postgres_connections", 1, "idle_in_transaction"),
        # With the 3 that OPEN may not look into.
        Reading("postgres_connections", 4, "other"),
        Reading("postgres_connections", 22, "limit"),
        Reading("postgres_oldest_transaction", 4.5),
    ]


@pytest.mark.django_db
def test_the_size_and_the_round_trips(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data_stores, "valkey_round_trip", lambda: 0.002)

    [size] = _read("postgres_size")
    [postgres] = _read("postgres_round_trip")

    assert size.value > 1_000_000
    assert 0 < postgres.value < 2
    assert _read("valkey_round_trip") == [Reading("valkey_round_trip", 0.002)]


def _count_postgres(
    monkeypatch: pytest.MonkeyPatch,
    more: Mapping[str, int] | None = None,
    reset_at: datetime | None = RESET,
) -> None:
    """What Postgres has counted, with ``more`` than at the start."""
    start = {"committed": 100, "rolled_back": 10, "deadlocks": 1}
    start |= {"hits": 1000, "reads": 200}
    counts = {name: value + (more or {}).get(name, 0) for name, value in start.items()}
    monkeypatch.setattr(
        data_stores,
        "postgres_counters",
        lambda: data_stores.PostgresCounters(**counts, reset_at=reset_at),
    )


MORE = {"committed": 40, "rolled_back": 2, "deadlocks": 1, "hits": 90, "reads": 10}
RATES = [
    Reading("postgres_transactions", 40, "committed"),
    Reading("postgres_transactions", 2, "rolled_back"),
    Reading("postgres_deadlocks", 1),
    Reading("postgres_hit_rate", 90),
]


@pytest.mark.django_db
def test_postgres_rates_are_what_was_counted_since_the_run_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_postgres(monkeypatch)
    assert _read("postgres_transactions", HOUR) == []
    _count_postgres(monkeypatch, MORE)

    # A run may be late in its 5 minutes, or early.
    assert _read("postgres_transactions", HOUR + 2 * STEP - timedelta(seconds=1)) == (
        RATES
    )
    # The next one counts from there.
    readings = _read("postgres_transactions", HOUR + 2 * STEP)
    assert [reading.value for reading in readings] == [0, 0, 0]


@pytest.mark.django_db
@pytest.mark.parametrize("steps", [0, 2, 3, -1])
def test_od21_a_reading_that_is_not_of_the_step_before_gives_a_gap(
    monkeypatch: pytest.MonkeyPatch, steps: int
) -> None:
    """Never a sum of several steps, as after a missed run."""
    _count_postgres(monkeypatch)
    _read("postgres_transactions", HOUR)
    _count_postgres(monkeypatch, MORE)

    assert _read("postgres_transactions", HOUR + steps * STEP) == []


@pytest.mark.django_db
@pytest.mark.parametrize("name", list(MORE))
def test_od21_a_counter_that_went_down_gives_a_gap(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _count_postgres(monkeypatch)
    _read("postgres_transactions", HOUR)
    _count_postgres(monkeypatch, MORE | {name: -1})

    assert _read("postgres_transactions", HOUR + STEP) == []


@pytest.mark.django_db
@pytest.mark.parametrize("reset_at", [None, RESET + STEP])
def test_od21_counters_that_were_reset_give_a_gap(
    monkeypatch: pytest.MonkeyPatch, reset_at: datetime | None
) -> None:
    """Also when they have passed their old numbers since."""
    _count_postgres(monkeypatch)
    _read("postgres_transactions", HOUR)
    _count_postgres(monkeypatch, more=MORE, reset_at=reset_at)

    assert _read("postgres_transactions", HOUR + STEP) == []


@pytest.mark.django_db
def test_counters_that_were_never_reset_give_rates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_postgres(monkeypatch, reset_at=None)
    _read("postgres_transactions", HOUR)
    _count_postgres(monkeypatch, more=MORE, reset_at=None)

    assert _read("postgres_transactions", HOUR + STEP) == RATES


OLD_SHAPES = [
    "made-up text",
    7,
    (HOUR,),
    (HOUR, None, {"committed": 1}),
    (HOUR, RESET, ["committed"]),
    (HOUR.replace(tzinfo=None), RESET, {}),
    (None, None, None),
    ("a", "b", "c"),
    (HOUR, None, {name: "1" for name in ("committed", "used_memory")}),
]


@pytest.mark.django_db
@pytest.mark.parametrize("old", OLD_SHAPES, ids=str)
def test_a_kept_reading_of_another_shape_gives_a_gap_once(
    monkeypatch: pytest.MonkeyPatch, old: object
) -> None:
    for store in ("postgres", "valkey"):
        cache.set(f"operations:previous:{store}", old)
    _count_postgres(monkeypatch)

    assert _read("postgres_transactions", HOUR + STEP) == []
    assert {r.metric for r in _read("valkey_memory", HOUR + STEP)} == {"valkey_memory"}
    _tell(monkeypatch, uptime_in_seconds=86_700)
    assert _read("postgres_transactions", HOUR + 2 * STEP)
    assert len(_read("valkey_memory", HOUR + 2 * STEP)) > 2


def _tell(monkeypatch: pytest.MonkeyPatch, **changed: int | None) -> None:
    """What Valkey answers, with some numbers changed or left out."""
    answer = {**VALKEY_INFO, **changed}
    kept = {name: value for name, value in answer.items() if value is not None}
    monkeypatch.setattr(data_stores, "_read_info", lambda: kept)


LATER = {
    # 6 minutes more than before, the longest time between two reads here.
    "uptime_in_seconds": 86_760,
    "total_commands_processed": 903_000,
    "keyspace_hits": 110,
    "keyspace_misses": 30,
    "evicted_keys": 1,
    "expired_keys": 720,
}
MEMORY = [
    Reading("valkey_memory", 5_000_000, "used"),
    Reading("valkey_memory", 100_000_000, "limit"),
]


def test_valkey_rates_are_what_was_counted_since_the_run_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _read("valkey_memory", HOUR) == MEMORY
    _tell(monkeypatch, **LATER)

    # 3,000 commands in the 6 minutes between the two runs.
    assert _read("valkey_memory", HOUR + timedelta(minutes=6)) == [
        *MEMORY,
        Reading("valkey_commands", 3000 / 360),
        Reading("valkey_hit_rate", 75),
        Reading("valkey_keys_removed", 0, "evicted"),
        Reading("valkey_keys_removed", 20, "expired"),
    ]


def test_od21_a_restart_of_valkey_gives_a_gap_and_keeps_the_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Also when it has counted more since than it had before."""
    _read("valkey_memory", HOUR)
    _tell(monkeypatch, **(LATER | {"uptime_in_seconds": 200}))

    assert _read("valkey_memory", HOUR + STEP) == MEMORY


def test_od21_no_reads_have_no_hit_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    _read("valkey_memory", HOUR)
    _tell(monkeypatch, uptime_in_seconds=86_700)

    names = {reading.metric for reading in _read("valkey_memory", HOUR + STEP)}

    assert names == {"valkey_memory", "valkey_commands", "valkey_keys_removed"}


@pytest.mark.parametrize("own", [None, 0])
def test_the_limit_of_valkey_is_its_own_or_the_setting(
    monkeypatch: pytest.MonkeyPatch, settings: Any, own: int | None
) -> None:
    settings.OPERATIONS_VALKEY_MEMORY_GIB = 1
    assert _read("valkey_memory", HOUR) == MEMORY

    _tell(monkeypatch, maxmemory=own)
    assert _read("valkey_memory", HOUR)[1].value == 2**30

    settings.OPERATIONS_VALKEY_MEMORY_GIB = None
    assert _read("valkey_memory", HOUR) == MEMORY[:1]


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["get", "set"])
def test_a_cache_that_fails_leaves_the_memory(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    def down(*args: Any) -> Any:
        raise ConnectionError("made-up host and port")

    monkeypatch.setattr(cache, name, down)

    assert _read("valkey_memory", HOUR) == MEMORY
    assert _read("postgres_transactions", HOUR) == []
    assert "ConnectionError" in caplog.text
    assert "made-up host" not in caplog.text


def test_the_time_limit_of_the_task_still_stops_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stop(*args: Any) -> Any:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(cache, "get", stop)

    with pytest.raises(SoftTimeLimitExceeded):
        _read("valkey_memory", HOUR)
