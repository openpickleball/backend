"""The parts of the Data stores tab (#809, ADR 0165).

How full Postgres and Valkey are, and what they do now. Each read stands
alone, so one that production refuses costs its own rows only. The reads are
in ``config/data_stores.py`` and the limits in
``apps/operations/thresholds.py``. The tab's status is judged in ``tabs.py``
from the size, the sessions, and Valkey's answer, because the overview runs
the same checks.

Rows that wait for cleanup are one total, and the last cleanup of each table
needs a permission: both follow how often people sign in (OD32).
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import linear_regression
from typing import TYPE_CHECKING, Any, Final

from apps.charts.components import (
    UNAVAILABLE,
    Meter,
    PointLike,
    RankingChart,
    RankingRow,
    Status,
    Unit,
    value_text,
)
from apps.operations.collectors import POSTGRES_SIZE
from apps.operations.dashboard import Unavailable, View, time_text
from apps.operations.thresholds import (
    FULL_PROBLEM,
    FULL_WARNING,
    TRANSACTION_WARNING,
    postgres_disk_bytes,
    valkey_limit,
)
from config import data_stores as stores

if TYPE_CHECKING:
    from config.operations import Check

LARGEST_SHOWN: Final = 15
FORECAST_DAYS: Final = 14
_DAY_SECONDS: Final = 86_400
_TWO_YEARS_OF_WEEKS: Final = 104


# What the status of the tab needs


def size(view: View) -> int:
    return view.need("postgres_size", lambda: stores.database_size())


def _sessions(view: View) -> "Check[stores.PostgresSessions]":
    return view.check("postgres_sessions", lambda: stores.postgres_sessions())


def sessions(view: View) -> stores.PostgresSessions:
    found = _sessions(view).value
    if found is None:
        raise Unavailable
    return found


def valkey(view: View) -> stores.ValkeyInfo:
    # With the cache down, asking the same Valkey would only wait again.
    if not view.cache_answers:
        raise Unavailable
    return view.need("valkey_info", lambda: stores.valkey_info(), database=False)


def _fullness(value: float, limit: float) -> Status:
    share = 100 * value / limit
    if share >= FULL_PROBLEM:
        return Status.PROBLEM
    return Status.WARNING if share >= FULL_WARNING else Status.OK


def _share(value: float, limit: float) -> str:
    return f"{math.floor(100 * value / limit)}%"


@dataclass(frozen=True, slots=True)
class Judged:
    status: Status
    text: str


def judge_size(found: int) -> list[Judged]:
    disk = postgres_disk_bytes()
    if disk is None:
        return []
    text = f"The database fills {_share(found, disk)} of the disk."
    return [Judged(_fullness(found, disk), text)]


def judge_sessions(found: stores.PostgresSessions) -> list[Judged]:
    share = _share(found.total, found.limit)
    late = found.oldest_transaction > TRANSACTION_WARNING.total_seconds()
    open_for = value_text(Unit.SECONDS, found.oldest_transaction)
    return [
        Judged(
            _fullness(found.total, found.limit),
            f"{share} of the connections to Postgres are in use.",
        ),
        Judged(
            Status.WARNING if late else Status.OK,
            f"A transaction has been open for {open_for}.",
        ),
    ]


def judge_valkey(found: stores.ValkeyInfo) -> list[Judged]:
    limit = valkey_limit(found.maxmemory)
    if limit is None:
        return []
    text = f"Valkey uses {_share(found.used_memory, limit)} of its memory."
    return [Judged(_fullness(found.used_memory, limit), text)]


# The disk


def forecast_text(points: Sequence[PointLike], disk: int | None) -> str:
    """When the disk is full, if the database keeps growing as it did.

    The growth is the slope of the line that fits all points best. A gap is
    left out (OD21).
    """
    known = [(point.at, point.value) for point in points if point.value is not None]
    days = len({at.astimezone(UTC).date() for at, _ in known})
    if days < FORECAST_DAYS:
        return (
            f"The estimate of the growth needs {FORECAST_DAYS} days of samples. "
            f"OPEN has {days} so far."
        )
    line = linear_regression(
        [at.timestamp() / _DAY_SECONDS for at, _ in known],
        [value for _, value in known],
    )
    growth = 7 * line.slope
    # Under one byte is a rounding error.
    if growth < 1:
        return "Estimate from the last 30 days: the database is not growing."
    grows = (
        "Estimate from the last 30 days: the database grows about "
        f"{value_text(Unit.BYTES, growth)} a week"
    )
    if disk is None:
        return f"{grows}."
    _, latest = known[-1]
    return f"{grows}, and the disk is full in {_weeks((disk - latest) / growth)}."


def _weeks(weeks: float) -> str:
    if weeks < 1:
        return "less than a week"
    if weeks > _TWO_YEARS_OF_WEEKS:
        return "more than 2 years"
    count = round(weeks)
    return f"about {count} {'week' if count == 1 else 'weeks'}"


def _forecast(view: View) -> str:
    from apps.operations import services
    from apps.operations.services import TimeRange

    # The last 30 days, whatever the range of the page is.
    history = view.check(
        "postgres_size_history",
        lambda: services.read_series([POSTGRES_SIZE.name], TimeRange.MONTH),
    )
    if history.value is None:
        return "The estimate is unavailable."
    [series] = history.value[POSTGRES_SIZE.name]
    return forecast_text(series.points, postgres_disk_bytes())


def disk(view: View) -> dict[str, Any]:
    found = view.check("postgres_size", lambda: stores.database_size())
    limit = postgres_disk_bytes()
    return {
        "meter": None
        if limit is None
        else _meter("postgres-disk", "Database on the disk", found.value, limit),
        "size": _text(found, lambda value: value_text(Unit.BYTES, value)),
        "forecast": _forecast(view),
    }


def _meter(element: str, title: str, value: int | None, limit: int) -> Meter:
    return Meter(
        id=element,
        title=title,
        unit=Unit.BYTES,
        value=value,
        limit=limit,
        status=Status.UNAVAILABLE if value is None else _fullness(value, limit),
        available=value is not None,
    )


# Postgres now


def _text[T](found: "Check[T]", text: Callable[[T], str]) -> str:
    return UNAVAILABLE if found.value is None else text(found.value)


def _in_use(found: stores.PostgresSessions) -> str:
    return f"{found.total:,} of {found.limit:,} ({_share(found.total, found.limit)})"


def _by_state(found: stores.PostgresSessions) -> str:
    counts = [
        (found.active, "active"),
        (found.idle, "idle"),
        (found.idle_in_transaction, "idle in a transaction"),
        (found.other, "other"),
    ]
    if found.hidden:
        # Postgres does not tell OPEN their state.
        counts.append((found.hidden, "of another database user"))
    return ", ".join(f"{count:,} {state}" for count, state in counts)


def _oldest(found: stores.PostgresSessions) -> str:
    text = "none"
    if found.oldest_transaction:
        text = value_text(Unit.SECONDS, found.oldest_transaction)
    # Postgres does not tell OPEN about those of another database user.
    return f"{text}, in OPEN's own connections only" if found.hidden else text


def postgres_now(view: View) -> dict[str, Any]:
    connections = _sessions(view)
    locks = view.check("waiting_locks", lambda: stores.waiting_locks())
    rows = view.check("dead_rows", lambda: stores.dead_rows())
    return {
        "rows": [
            ("Connections in use", _text(connections, _in_use)),
            ("Connections by state", _text(connections, _by_state)),
            ("Longest open transaction", _text(connections, _oldest)),
            ("Locks waited on", _text(locks, "{:,}".format)),
            ("Rows waiting for cleanup", _text(rows, "{:,}".format)),
        ]
    }


# The tables


def _ranking(
    element: str, title: str, relations: Sequence[stores.Relation]
) -> RankingChart:
    largest = sorted(relations, key=lambda one: one.size, reverse=True)
    return RankingChart(
        id=element,
        title=title,
        unit=Unit.BYTES,
        x_label="Size",
        ranked=[RankingRow(one.name, one.size) for one in largest[:LARGEST_SHOWN]],
    )


def largest(view: View) -> dict[str, Any]:
    sizes = view.need("relation_sizes", lambda: stores.relation_sizes())
    return {
        "charts": [
            _ranking(
                "postgres-largest-tables",
                "Largest tables, with their indexes",
                sizes.tables,
            ),
            _ranking("postgres-largest-indexes", "Largest indexes", sizes.indexes),
        ]
    }


def last_cleanups(view: View) -> dict[str, Any]:
    """The table that has waited longest first."""
    found = view.need("last_cleanups", lambda: stores.last_cleanups())
    never = datetime.min.replace(tzinfo=UTC)
    waiting = sorted(found, key=lambda one: (one.at or never, one.name))
    return {
        "rows": [(one.name, time_text(one.at, view, none="never")) for one in waiting]
    }


# Valkey now


def valkey_now(view: View) -> dict[str, Any]:
    found = valkey(view)
    limit = valkey_limit(found.maxmemory)
    clients = f"{found.connected_clients:,}"
    if found.maxclients:
        clients += f" of {found.maxclients:,}"
    rows = [
        ("Clients", clients),
        ("Commands a second", f"{found.instantaneous_ops_per_sec:,}"),
        ("Running for", value_text(Unit.SECONDS, found.uptime_in_seconds)),
    ]
    if limit is None:
        used = value_text(Unit.BYTES, found.used_memory)
        rows.insert(0, ("Memory", f"{used}. The limit is not known."))
    return {
        "meter": None
        if limit is None
        else _meter("valkey-memory-now", "Memory of Valkey", found.used_memory, limit),
        "rows": rows,
    }
