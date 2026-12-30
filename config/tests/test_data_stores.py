"""What OPEN reads about Postgres and Valkey for the staff Operations pages
(#809, ADR 0165). Made-up data only."""

import contextlib
import re
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.database.tests.test_app_user_grants import _grants_sql
from config import data_stores, operations

POSTGRES_READS: tuple[Callable[[], Any], ...] = (
    data_stores.postgres_sessions,
    data_stores.waiting_locks,
    data_stores.database_size,
    data_stores.dead_rows,
    data_stores.relation_sizes,
    data_stores.last_cleanups,
    data_stores.postgres_counters,
    data_stores.postgres_round_trip,
)
SECRET = "made-up-secret"
# Before the fixture of the root conftest.py replaces it.
READ_INFO = data_stores._read_info


def _execute(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


def _one(sql: str) -> Any:
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone()[0]


@contextlib.contextmanager
def _session(**changed: str) -> Iterator[psycopg.Connection]:
    """Another session of the test database."""
    params = connection.get_connection_params()
    names = ("host", "port", "user", "password", "dbname")
    login = {name: params[name] for name in names if name in params}
    with psycopg.connect(**(login | changed)) as other:
        yield other


# Postgres


@pytest.fixture
def login(transactional_db: None) -> Iterator[dict[str, str]]:
    """A role that can sign in. It sees its own sessions only, so what other
    tests do at the same time does not count."""
    name, password = f"open_test_{uuid.uuid4().hex[:12]}", uuid.uuid4().hex
    _execute(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'")
    yield {"user": name, "password": password}
    _execute(f"DROP ROLE {name}")


def test_the_sessions_are_counted_by_state(
    login: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with _session(**login) as asking, _session(**login) as second:
        monkeypatch.setattr(data_stores, "connection", asking)
        asking.execute("SELECT pg_sleep(0.2)")

        alone = data_stores.postgres_sessions()

        assert (alone.active, alone.idle, alone.idle_in_transaction) == (1, 1, 0)
        # The transaction that asks is open, and does not count.
        assert alone.oldest_transaction == 0

        second.execute("SELECT 1")
        asking.execute("SELECT pg_sleep(0.1)")
        asking.rollback()
        found = data_stores.postgres_sessions()

        assert (found.active, found.idle, found.idle_in_transaction) == (1, 0, 1)
        assert 0.1 <= found.oldest_transaction < 60
        # Django's own session is one of another role.
        assert found.hidden >= 1
        assert found.other == 0
        assert found.total == 2 + found.hidden

        with contextlib.suppress(psycopg.Error):
            second.execute("SELECT 1 / 0")
        asking.rollback()
        # An aborted transaction is still open.
        assert data_stores.postgres_sessions().idle_in_transaction == 1


@pytest.mark.django_db
def test_the_limit_leaves_out_the_reserved_connections() -> None:
    limit = _one(
        "SELECT current_setting('max_connections')::int"
        " - current_setting('superuser_reserved_connections')::int"
        " - current_setting('reserved_connections')::int"
    )

    assert data_stores.postgres_sessions().limit == limit


@pytest.mark.django_db(transaction=True)
def test_a_session_that_waits_for_a_lock_is_counted() -> None:
    with _session() as holder, _session() as waiter:
        holder.execute("SELECT pg_advisory_xact_lock(809)")
        waiter.execute("SET lock_timeout = '20s'")
        pid = waiter.info.backend_pid
        waiter.pgconn.send_query(b"SELECT pg_advisory_xact_lock(809)")
        for _ in range(200):
            if _one(
                "SELECT count(*) FROM pg_stat_activity"  # noqa: S608 - a number
                f" WHERE pid = {pid} AND wait_event_type = 'Lock'"
            ):
                break
            _execute("SELECT pg_sleep(0.05)")
        during = data_stores.waiting_locks()
        holder.rollback()
        while waiter.pgconn.get_result():
            pass

    assert during >= 1


@pytest.mark.django_db
def test_the_size_is_that_of_this_database() -> None:
    size = data_stores.database_size()

    assert size == _one("SELECT pg_database_size(current_database())")


@pytest.mark.django_db
def test_the_sizes_name_only_tables_and_indexes_of_open() -> None:
    """The name of any other could be anything."""
    _execute(f'CREATE TABLE public."{SECRET}" (id int PRIMARY KEY)')

    sizes = data_stores.relation_sizes()

    tables = {table.name: table.size for table in sizes.tables}
    indexes = {index.name: index.size for index in sizes.indexes}
    assert {"accounts_user", "django_migrations", "operations_sample"} <= tables.keys()
    # The table between two models has no model of its own.
    assert "accounts_user_groups" in tables
    assert "accounts_user_pkey" in indexes
    assert SECRET not in str(sizes)
    # With its indexes.
    assert tables["accounts_user"] == _one(
        "SELECT pg_total_relation_size('accounts_user')"
    )
    assert indexes["accounts_user_pkey"] == _one(
        "SELECT pg_relation_size('accounts_user_pkey')"
    )


@pytest.mark.django_db(transaction=True)
def test_the_sizes_never_wait_long_behind_a_migration() -> None:
    with _session() as migration:
        migration.execute("LOCK TABLE accounts_user IN ACCESS EXCLUSIVE MODE")

        with pytest.raises(DatabaseError) as raised:
            operations.db_check(data_stores.relation_sizes)()

        # lock_not_available, not the end of the statement timeout.
        assert getattr(raised.value.__cause__, "sqlstate", None) == "55P03"
        migration.rollback()


@pytest.mark.django_db(transaction=True)
def test_the_cleanups_and_the_rows_that_wait_for_one() -> None:
    table = "django_migrations"
    _execute(f'CREATE TABLE IF NOT EXISTS public."{SECRET}" (id int)')
    try:
        _execute(f"VACUUM {table}")
        _execute("SELECT pg_stat_force_next_flush()")

        cleanups = {row.name: row.at for row in data_stores.last_cleanups()}

        assert SECRET not in cleanups
        assert {"accounts_user", table} <= cleanups.keys()
        at = cleanups[table]
        assert at is not None
        assert datetime.now(UTC) - at < timedelta(minutes=5)
        assert all(at is None or at.tzinfo for at in cleanups.values())
        _execute("UPDATE django_migrations SET name = name")
        _execute("SELECT pg_stat_force_next_flush()")
        assert data_stores.dead_rows() > 0
        # In one transaction the statistics stay the same.
        with transaction.atomic():
            assert data_stores.dead_rows() == _one(
                "SELECT coalesce(sum(n_dead_tup), 0)::bigint FROM pg_stat_user_tables"
            )
    finally:
        _execute(f'DROP TABLE public."{SECRET}"')


@pytest.mark.django_db
def test_the_counters_are_those_of_this_database() -> None:
    found = data_stores.postgres_counters()

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT xact_commit, xact_rollback, deadlocks, blks_hit, blks_read,"
            " stats_reset FROM pg_stat_database WHERE datname = current_database()"
        )
        row = cursor.fetchone()
    assert (
        found.committed,
        found.rolled_back,
        found.deadlocks,
        found.hits,
        found.reads,
        found.reset_at,
    ) == row


@pytest.mark.django_db
def test_the_round_trip_to_postgres_is_a_short_time() -> None:
    assert 0 < data_stores.postgres_round_trip() < 2


@pytest.mark.django_db
@pytest.mark.parametrize("read", POSTGRES_READS, ids=lambda read: read.__name__)
def test_no_read_of_postgres_takes_a_lock_that_blocks_others(
    read: Callable[[], Any],
) -> None:
    operations.db_check(read)()

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT mode FROM pg_locks"
            " WHERE pid = pg_backend_pid() AND locktype = 'relation'"
        )
        modes = {mode for (mode,) in cursor.fetchall()}
    assert modes <= {"AccessShareLock"}


@pytest.mark.django_db
def test_od3_no_read_names_what_tells_of_a_person() -> None:
    with CaptureQueriesContext(connection) as queries:
        for read in POSTGRES_READS:
            read()

    text = " ".join(query["sql"].lower() for query in queries)
    assert "pg_stat_activity" in text
    for column in (
        "query",
        "usename",
        "client_addr",
        "client_hostname",
        "client_port",
        "application_name",
        "select *",
    ):
        assert not re.search(rf"(?<![a-z_]){re.escape(column)}", text), column


# As the app's own user in production


@pytest.fixture
def role() -> str:
    """A role with the grants of ``open_app``, for this transaction."""
    name = f"open_app_test_{uuid.uuid4().hex[:12]}"
    _execute(f'CREATE ROLE "{name}" NOLOGIN')
    _execute(_grants_sql(name))
    return name


@pytest.mark.django_db
def test_the_apps_user_may_read_everything(role: str) -> None:
    _execute(f'SET LOCAL ROLE "{role}"')

    for read in POSTGRES_READS:
        operations.db_check(read)()


@pytest.mark.django_db
def test_a_session_of_another_role_is_counted_as_hidden(role: str) -> None:
    with _session() as other:
        other.execute("SELECT 1")
        _execute(f'SET LOCAL ROLE "{role}"')
        found = data_stores.postgres_sessions()

    # Not even this session is one of the role that asks.
    assert found.hidden == found.total >= 2
    assert found.idle_in_transaction == found.other == 0
    assert found.oldest_transaction == 0


@pytest.mark.django_db
def test_a_view_that_is_refused_raises(role: str) -> None:
    _execute("REVOKE SELECT ON pg_catalog.pg_stat_activity FROM PUBLIC")
    _execute(f'SET LOCAL ROLE "{role}"')

    with pytest.raises(DatabaseError), transaction.atomic():
        data_stores.postgres_sessions()
    assert data_stores.waiting_locks() >= 0


# Valkey

INFO = {
    "redis_version": "7.2.4",
    "executable": f"/data/{SECRET}",
    "config_file": f"/etc/{SECRET}.conf",
    "tcp_port": 6379,
    "maxmemory_human": SECRET,
    "used_memory": 5_000_000,
    "maxmemory": 100_000_000,
    "connected_clients": 9,
    "maxclients": 10_000,
    "uptime_in_seconds": 86_400,
    "instantaneous_ops_per_sec": 12,
    "total_commands_processed": 900_000,
    "keyspace_hits": 80,
    "keyspace_misses": 20,
    "evicted_keys": 1,
    "expired_keys": 700,
}


class _Client:
    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.asked: tuple[str, ...] = ()

    def info(self, *sections: str) -> dict[str, Any]:
        self.asked = sections
        return self.answer


@pytest.fixture
def valkey(monkeypatch: pytest.MonkeyPatch) -> _Client:
    """The broker's connection, with a made-up answer to ``INFO``."""
    client = _Client(dict(INFO))

    class Connection:
        default_channel = type("Channel", (), {"client": client})()

        def __enter__(self) -> "Connection":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def ensure_connection(self, max_retries: int) -> None:
            assert max_retries == 0

    monkeypatch.setattr(operations, "_broker_connection", Connection)
    monkeypatch.setattr(data_stores, "_read_info", READ_INFO)
    return client


def test_od3_only_the_listed_numbers_are_kept(valkey: _Client) -> None:
    found = data_stores.valkey_info()

    assert found == data_stores.ValkeyInfo(
        used_memory=5_000_000,
        maxmemory=100_000_000,
        connected_clients=9,
        maxclients=10_000,
        uptime_in_seconds=86_400,
        instantaneous_ops_per_sec=12,
        total_commands_processed=900_000,
        keyspace_hits=80,
        keyspace_misses=20,
        evicted_keys=1,
        expired_keys=700,
    )
    assert SECRET not in repr(found)
    # Not the names of keys, clients, or errors.
    assert valkey.asked == ("server", "clients", "memory", "stats")


def test_only_the_limits_may_be_missing(valkey: _Client) -> None:
    del valkey.answer["maxmemory"], valkey.answer["maxclients"]
    found = data_stores.valkey_info()
    assert (found.maxmemory, found.maxclients) == (None, None)

    del valkey.answer["evicted_keys"]
    with pytest.raises(ValueError, match="evicted_keys"):
        data_stores.valkey_info()


@pytest.mark.parametrize("name", ["used_memory", "maxmemory"])
@pytest.mark.parametrize("bad", [SECRET, 1.5, True, None, -1])
def test_a_value_that_is_no_whole_number_raises(
    valkey: _Client, name: str, bad: object
) -> None:
    valkey.answer[name] = bad

    with pytest.raises(ValueError, match=name) as raised:
        data_stores.valkey_info()

    assert SECRET not in str(raised.value)


def test_the_round_trip_to_valkey_warms_the_connection_up_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    clock = iter([100.0, 100.25])

    def get(key: str) -> None:
        asked.append(key)

    def perf_counter() -> float:
        # Not started before the first read came back.
        assert asked
        return next(clock)

    monkeypatch.setattr(cache, "get", get)
    monkeypatch.setattr(data_stores, "perf_counter", perf_counter)

    assert data_stores.valkey_round_trip() == 0.25
    assert len(asked) == 2
    assert len(set(asked)) == 1
