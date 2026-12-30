"""What OPEN reads about the health of Postgres and Valkey (#809).

For the Data stores tab of the staff Operations pages and for the samples
behind its charts. The rules of ``config/operations.py`` apply: these
functions only read, and a caller runs them through ``run_check()`` or a
collector, so that one that is refused leaves the others alone. The Postgres
ones run under ``db_check()``, with its statement timeout.

They return numbers, times, and the names of OPEN's own tables and indexes.
Sessions are counted in SQL, so no row of one reaches Python. Never select a
query's text, a user, an application name, or an address, and never ask
``INFO`` for more than the listed sections (ADR 0165, OD3).

No statement takes more than an ``ACCESS SHARE`` lock.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import datetime
from time import perf_counter
from typing import Any, Final

from django.apps import apps
from django.core.cache import cache
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

# How long the sizes wait for a migration that holds a table.
_LOCK_TIMEOUT_MS: Final = 200
# Never set. The round trip reads it.
_ROUND_TRIP_KEY: Final = "operations:round-trip"


def _open_tables() -> list[str]:
    """The tables of the models, those between two models included."""
    models = apps.get_models(include_auto_created=True)
    tables = {str(model._meta.db_table) for model in models}
    return sorted({*tables, str(MigrationRecorder.Migration._meta.db_table)})


def _row(sql: str) -> tuple[Any, ...]:
    with connection.cursor() as cursor:
        cursor.execute(sql)
        found: tuple[Any, ...] = cursor.fetchone()
    return found


# Postgres


@dataclass(frozen=True, slots=True)
class PostgresSessions:
    """The connections of clients to the whole cluster, by state.

    Postgres shows a role the state of its own sessions only. ``hidden``
    counts the others, and ``oldest_transaction`` leaves them out.
    """

    total: int
    active: int
    idle: int
    idle_in_transaction: int
    hidden: int
    # In seconds, 0 when none is open. The session that asks is left out.
    oldest_transaction: float
    # How many connections the app may have open.
    limit: int

    @property
    def other(self) -> int:
        known = self.active + self.idle + self.idle_in_transaction
        return self.total - known - self.hidden


def postgres_sessions() -> PostgresSessions:
    # Background processes have no database or no role. A parallel worker has
    # both, but does not count against the limit. ``reserved_connections`` is
    # there from Postgres 16 on.
    row = _row(
        """
        SELECT count(*),
               count(*) FILTER (WHERE state = 'active'),
               count(*) FILTER (WHERE state = 'idle'),
               count(*) FILTER (WHERE state LIKE 'idle in transaction%'),
               count(*) FILTER (WHERE state IS NULL),
               coalesce(max(extract(epoch FROM clock_timestamp() - xact_start))
                        FILTER (WHERE pid <> pg_backend_pid()), 0),
               (SELECT sum(CASE name WHEN 'max_connections' THEN setting::int
                           ELSE -setting::int END)
                FROM pg_settings
                WHERE name IN ('max_connections', 'reserved_connections',
                               'superuser_reserved_connections'))
        FROM pg_stat_activity
        WHERE datid IS NOT NULL AND usesysid IS NOT NULL
          AND backend_type IS DISTINCT FROM 'parallel worker'
        """
    )
    *counts, oldest, limit = row
    total, active, idle, idle_in_transaction, hidden = map(int, counts)
    return PostgresSessions(
        total=total,
        active=active,
        idle=idle,
        idle_in_transaction=idle_in_transaction,
        hidden=hidden,
        oldest_transaction=max(0.0, float(oldest)),
        limit=int(limit),
    )


def waiting_locks() -> int:
    """How many sessions wait for a lock now."""
    return int(_row("SELECT count(*) FROM pg_locks WHERE NOT granted")[0])


def database_size() -> int:
    """The bytes of OPEN's database. The disk also holds the write-ahead log
    and other files."""
    return int(_row("SELECT pg_database_size(current_database())")[0])


def dead_rows() -> int:
    """The rows of all tables that wait for cleanup, as one total (OD32)."""
    sql = "SELECT coalesce(sum(n_dead_tup), 0) FROM pg_stat_user_tables"
    return int(_row(sql)[0])


@dataclass(frozen=True, slots=True)
class Relation:
    name: str
    size: int


@dataclass(frozen=True, slots=True)
class RelationSizes:
    # The size of a table includes its indexes.
    tables: tuple[Relation, ...]
    indexes: tuple[Relation, ...]


def relation_sizes() -> RelationSizes:
    """The size of each of OPEN's tables and of each of their indexes.

    Postgres opens each one for a moment, so this would wait behind a
    migration that holds a table. It gives up after a short time instead.
    Only inside a transaction, which ``db_check()`` opens.
    """
    names = _open_tables()
    with connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL lock_timeout = {int(_LOCK_TIMEOUT_MS)}")
        cursor.execute(
            """
            SELECT relname, pg_total_relation_size(oid)
            FROM pg_class
            WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'
              AND relname = ANY(%s)
            """,
            [names],
        )
        tables = _relations(cursor.fetchall())
        cursor.execute(
            """
            SELECT found.relname, pg_relation_size(found.oid)
            FROM pg_index
            JOIN pg_class AS owner ON owner.oid = pg_index.indrelid
            JOIN pg_class AS found ON found.oid = pg_index.indexrelid
            WHERE owner.relnamespace = 'public'::regnamespace
              AND owner.relname = ANY(%s)
            """,
            [names],
        )
        return RelationSizes(tables=tables, indexes=_relations(cursor.fetchall()))


def _relations(rows: list[tuple[str, int | None]]) -> tuple[Relation, ...]:
    # The size is null for one that was dropped meanwhile.
    return tuple(Relation(name, size) for name, size in rows if size is not None)


@dataclass(frozen=True, slots=True)
class Cleanup:
    name: str
    at: datetime | None


def last_cleanups() -> tuple[Cleanup, ...]:
    """When each of OPEN's tables was last vacuumed, by hand or by itself."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT relname, greatest(last_vacuum, last_autovacuum)
            FROM pg_stat_user_tables
            WHERE schemaname = 'public' AND relname = ANY(%s)
            ORDER BY relname
            """,
            [_open_tables()],
        )
        return tuple(Cleanup(name, at) for name, at in cursor.fetchall())


@dataclass(frozen=True, slots=True)
class PostgresCounters:
    """What Postgres has counted for this database since ``reset_at``."""

    committed: int
    rolled_back: int
    deadlocks: int
    # Blocks found in Postgres's own memory, and those that were not.
    hits: int
    reads: int
    reset_at: datetime | None


def postgres_counters() -> PostgresCounters:
    return PostgresCounters(
        *_row(
            """
            SELECT xact_commit, xact_rollback, deadlocks, blks_hit, blks_read,
                   stats_reset
            FROM pg_stat_database WHERE datname = current_database()
            """
        )
    )


def postgres_round_trip() -> float:
    """The seconds that the smallest query takes, there and back."""
    with connection.cursor() as cursor:
        # The cursor has opened the connection, so its cost is not counted.
        started = perf_counter()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        return perf_counter() - started


# Valkey


@dataclass(frozen=True, slots=True)
class ValkeyInfo:
    """The only fields of ``INFO`` that OPEN keeps, by their own names."""

    used_memory: int
    connected_clients: int
    uptime_in_seconds: int
    instantaneous_ops_per_sec: int
    total_commands_processed: int
    keyspace_hits: int
    keyspace_misses: int
    evicted_keys: int
    expired_keys: int
    # A managed service may leave these out. 0 is no limit.
    maxmemory: int | None = None
    maxclients: int | None = None


_MAY_BE_MISSING: Final = ("maxmemory", "maxclients")


def valkey_info() -> ValkeyInfo:
    answer = _read_info()
    return ValkeyInfo(
        **{
            field.name: _whole_number(answer, field.name)
            for field in fields(ValkeyInfo)
            if field.name in answer or field.name not in _MAY_BE_MISSING
        }
    )


def _read_info() -> Mapping[str, object]:
    """The answer to ``INFO``, which also holds hosts and paths."""
    # Not at the top: it loads the match admin and the engine.
    from config.operations import _broker_connection

    with _broker_connection() as conn:
        conn.ensure_connection(max_retries=0)
        channel: Any = conn.default_channel
        answer: Mapping[str, object] = channel.client.info(
            "server", "clients", "memory", "stats"
        )
    return answer


def _whole_number(answer: Mapping[str, object], name: str) -> int:
    value = answer.get(name)
    # Never quoted: it could be any text. A bool is an int too.
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"no whole number for {name}")
    return value


def valkey_round_trip() -> float:
    """The seconds that one read of the cache takes, there and back."""
    # The first read may have to connect.
    cache.get(_ROUND_TRIP_KEY)
    started = perf_counter()
    cache.get(_ROUND_TRIP_KEY)
    return perf_counter() - started
