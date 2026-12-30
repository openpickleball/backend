"""The Data stores tab (#809, ADR 0165: OD2, OD3, OD21, OD26, OD32): how full
Postgres and Valkey are and how well they work. Made-up data only."""

import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Point, Status
from apps.database.tests.test_app_user_grants import _grants_sql
from apps.operations import data_stores, services
from apps.operations.dashboard import Finding, Runbook, View
from apps.operations.models import Sample
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from config import data_stores as stores
from config import operations
from config.tests.valkey_info import HIDDEN, VALKEY_INFO

pytestmark = pytest.mark.django_db

GIB = 2**30
DAY = timedelta(days=1)
WEEK_OF_BYTES = 70_000_000
NOW = datetime(2026, 3, 9, 12, tzinfo=UTC)
SECRET = "made-up host and port"
SESSIONS = stores.PostgresSessions(
    total=11,
    active=2,
    idle=5,
    idle_in_transaction=1,
    hidden=0,
    oldest_transaction=4.5,
    limit=22,
)
NO_CLEANUP_FOR_STAFF = "last-cleanup-of-each-table"


@pytest.fixture(autouse=True)
def _limits(settings: Any) -> None:
    settings.OPERATIONS_POSTGRES_DISK_GIB = 10
    settings.OPERATIONS_VALKEY_MEMORY_GIB = 1


@pytest.fixture
def staff_client(client: Client) -> Client:
    """Staff without any permission."""
    client.force_login(UserFactory.create(is_staff=True))
    return client


def _down(*args: Any, **kwargs: Any) -> Any:
    raise ConnectionError(SECRET)


def _html(client: Client, time_range: str = "24h") -> str:
    url = reverse("admin:operations_tab", args=["data-stores"])
    response = client.get(f"{url}?range={time_range}")
    assert response.status_code == 200
    return response.content.decode()


def _section(html: str, name: str) -> str:
    """The HTML of one section, up to the next part of the page."""
    found = re.search(
        rf'<div class="module" id="ops-{name}">.*?'
        r'(?=<div class="module" id="ops-|<div class="chart chart-plotted'
        r'|<ul class="operations-links|\Z)',
        html,
        re.S,
    )
    assert found, name
    return found.group()


def _text(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _rows(html: str, name: str) -> dict[str, str]:
    return {
        title: _text(rest)
        for title, rest in re.findall(
            r'<th scope="row">([^<]+)</th>(.*?)</tr>', _section(html, name), re.S
        )
    }


# The estimate


def _history(days: float, growth: float, start: float = 4e9) -> list[Point]:
    """A point every 4 hours, that grows by ``growth`` bytes a day."""
    count = int(days * 6)
    return [
        Point(NOW - DAY * (count - 1 - n) / 6, start + growth * n / 6)
        for n in range(count)
    ]


def _forecast(points: list[Point], disk: int | None = 10 * GIB) -> str:
    text: str = data_stores.forecast_text(points, disk)
    return text


def test_the_estimate_says_when_the_disk_is_full() -> None:
    text = _forecast(_history(20, WEEK_OF_BYTES / 7))

    # (10 GiB - 4.2 GB) / 70 MB
    assert "stimate" in text
    assert "about 70 MB a week" in text
    assert "full in about 93 weeks" in text


@pytest.mark.parametrize(("days", "known"), [(13, False), (14, True)])
def test_the_estimate_needs_14_days(days: int, known: bool) -> None:
    # One point on each of the last days.
    points = [Point(NOW - n * DAY, 4e9 - n * 1e7) for n in reversed(range(days))]

    text = _forecast(points)

    assert "stimate" in text
    assert ("weeks" in text) is known
    if not known:
        assert "14 days" in text
        assert "13 so far" in text


def test_od21_a_day_without_a_sample_does_not_count() -> None:
    points = [Point(NOW - n * DAY, 4e9 - n * 1e7) for n in reversed(range(14))]
    points[3] = Point(points[3].at, None)
    assert "13 so far" in _forecast(points)
    assert "0 so far" in _forecast([])

    # A gap in a longer history changes nothing.
    history = _history(20, WEEK_OF_BYTES / 7)
    history[5:20] = [Point(point.at, None) for point in history[5:20]]
    assert "full in about 93 weeks" in _forecast(history)


@pytest.mark.parametrize("growth", [0, -1e7])
def test_a_database_that_does_not_grow_never_fills_the_disk(growth: float) -> None:
    text = _forecast(_history(20, growth))

    assert "stimate" in text
    assert "not growing" in text
    assert "full" not in text


def test_a_rounding_error_is_no_growth() -> None:
    assert "not growing" in _forecast(_history(29, 0, start=4_123_456_789.3))


@pytest.mark.parametrize(
    ("growth", "left", "words"),
    [
        (2e9, 1e9, "less than a week"),
        (1e9, 7.1e9, "about 1 week."),
        (1e9, 14.1e9, "about 2 weeks."),
        (1e6, 4e9, "more than 2 years"),
    ],
)
def test_the_ends_of_the_estimate(growth: float, left: float, words: str) -> None:
    disk = 100 * GIB
    points = _history(14, growth)
    last = points[-1].value or 0
    moved = [Point(p.at, (p.value or 0) + disk - left - last) for p in points]

    assert words in _forecast(moved, disk=disk)


def test_a_database_larger_than_the_disk_is_full_in_less_than_a_week() -> None:
    assert "less than a week" in _forecast(_history(20, 1e7), disk=GIB)


def test_without_a_disk_the_estimate_tells_the_growth_alone() -> None:
    text = _forecast(_history(20, WEEK_OF_BYTES / 7), disk=None)

    assert "stimate" in text
    assert "about 70 MB a week" in text
    assert "full" not in text


def test_the_estimate_on_the_page_uses_30_days_in_every_range(
    staff_client: Client,
) -> None:
    now = timezone.now()
    Sample.objects.bulk_create(
        Sample(metric="postgres_size", at=now - n * DAY, value=4e9 - n * 1e7)
        for n in range(20)
    )

    for time_range in TimeRange:
        disk = _text(_section(_html(staff_client, time_range.slug), "disk"))
        assert "about 70 MB a week" in disk


# The sections


def test_the_disk_with_and_without_its_size(
    staff_client: Client, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stores, "database_size", lambda: 9 * GIB)
    disk = _section(_html(staff_client), "disk")

    assert 'id="postgres-disk"' in disk
    assert "chart-is-problem" in disk
    assert "90% used" in _text(disk)
    assert "0 so far" in _text(disk)
    assert "write-ahead log" in _text(disk)

    settings.OPERATIONS_POSTGRES_DISK_GIB = None
    disk = _section(_html(staff_client), "disk")
    assert 'id="postgres-disk"' not in disk
    assert "9.66 GB" in _text(disk)
    assert "The size of the disk is not set." in _text(disk)


def test_what_postgres_does_now(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stores, "postgres_sessions", lambda: SESSIONS)
    monkeypatch.setattr(stores, "waiting_locks", lambda: 2)
    monkeypatch.setattr(stores, "dead_rows", lambda: 12_345)

    assert _rows(_html(staff_client), "postgres-now") == {
        "Connections in use": "11 of 22 (50%)",
        "Connections by state": "2 active, 5 idle, 1 idle in a transaction, 3 other",
        "Longest open transaction": "4.5 s",
        "Locks waited on": "2",
        "Rows waiting for cleanup": "12,345",
    }


def test_the_page_says_which_connections_it_may_not_look_into(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = stores.PostgresSessions(4, 1, 0, 0, 3, 0, 22)
    monkeypatch.setattr(stores, "postgres_sessions", lambda: found)

    rows = _rows(_html(staff_client), "postgres-now")

    assert rows["Connections by state"].startswith("1 active, 0 idle, ")
    assert "3 of another database user" in rows["Connections by state"]
    assert rows["Longest open transaction"] == "none"


def test_the_largest_tables_and_indexes(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    def many(name: str) -> tuple[stores.Relation, ...]:
        return tuple(stores.Relation(f"{name}_{n:02}", n * 1000) for n in range(1, 21))

    sizes = stores.RelationSizes(tables=many("table"), indexes=many("index"))
    monkeypatch.setattr(stores, "relation_sizes", lambda: sizes)

    section = _section(_html(staff_client), "largest-tables-and-indexes")

    for name in ("table", "index"):
        shown = re.findall(rf'<th scope="row">({name}_\d+)<', section)
        assert shown == [f"{name}_{n:02}" for n in range(20, 5, -1)]


def test_the_real_reads_fill_every_section(client: Client) -> None:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))

    html = _html(client)

    assert "unavailable" not in html
    assert "accounts_user" in _section(html, "largest-tables-and-indexes")
    assert "accounts_user" in _rows(html, NO_CLEANUP_FOR_STAFF)
    assert "of 10.7 GB" in _text(_section(html, "disk"))


def test_the_last_cleanups_start_with_the_table_that_waits_longest(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    now = timezone.now()
    cleanups = (
        stores.Cleanup("a_new", now - timedelta(hours=1)),
        stores.Cleanup("b_old", now - 3 * DAY),
        stores.Cleanup("c_never", None),
    )
    monkeypatch.setattr(stores, "last_cleanups", lambda: cleanups)

    rows = _rows(_html(client), NO_CLEANUP_FOR_STAFF)

    assert list(rows) == ["c_never", "b_old", "a_new"]
    assert rows["c_never"] == "never"
    assert "3 days ago" in rows["b_old"]


def test_od32_the_last_cleanups_need_a_permission(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The table of the Accounts is cleaned after a number of sign-ins."""
    asked: list[int] = []

    def cleanups() -> tuple[stores.Cleanup, ...]:
        asked.append(1)
        return (stores.Cleanup("accounts_user", None),)

    monkeypatch.setattr(stores, "last_cleanups", cleanups)
    user: User = UserFactory.create(is_staff=True)
    client.force_login(user)

    assert NO_CLEANUP_FOR_STAFF not in _html(client)
    assert not asked
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="view_user")
    )
    assert NO_CLEANUP_FOR_STAFF in _html(client)
    assert asked


def _tell(monkeypatch: pytest.MonkeyPatch, **changed: int | None) -> None:
    answer = {**VALKEY_INFO, **changed}
    kept = {name: value for name, value in answer.items() if value is not None}
    monkeypatch.setattr(stores, "_read_info", lambda: kept)


def test_what_valkey_does_now(
    staff_client: Client, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    html = _html(staff_client)
    assert "5% used: 5 MB of 100 MB" in _text(_section(html, "valkey-now"))
    assert _rows(html, "valkey-now") == {
        "Clients": "9 of 10,000",
        "Commands a second": "12",
        "Running for": "24 h",
    }
    assert HIDDEN not in html

    settings.OPERATIONS_VALKEY_MEMORY_GIB = None
    _tell(monkeypatch, maxmemory=0, maxclients=None)
    html = _html(staff_client)
    assert 'id="valkey-memory-now"' not in html
    rows = _rows(html, "valkey-now")
    assert rows["Memory"] == "5 MB. The limit is not known."
    assert rows["Clients"] == "9"


def test_the_charts_of_the_tab(staff_client: Client) -> None:
    html = _html(staff_client)
    ids = re.findall(
        r'<div class="chart[^"]*" id="((?:postgres|valkey)-[a-z-]+)"', html
    )
    sections = {
        "postgres-disk",
        "postgres-largest-tables",
        "postgres-largest-indexes",
        "valkey-memory-now",
    }

    assert [one for one in ids if one not in sections] == [
        "postgres-size",
        "postgres-connections",
        "postgres-transactions",
        "postgres-deadlocks",
        "postgres-oldest-transaction",
        "postgres-hit-rate",
        "postgres-round-trip",
        "valkey-memory",
        "valkey-commands",
        "valkey-hit-rate",
        "valkey-keys-removed",
        "valkey-round-trip",
    ]


# A part that fails


@pytest.mark.parametrize(
    ("name", "rows"),
    [
        (
            "postgres_sessions",
            {
                "Connections in use",
                "Connections by state",
                "Longest open transaction",
            },
        ),
        ("waiting_locks", {"Locks waited on"}),
        ("dead_rows", {"Rows waiting for cleanup"}),
    ],
)
def test_a_refused_read_leaves_the_other_rows(
    staff_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    name: str,
    rows: set[str],
) -> None:
    monkeypatch.setattr(stores, name, _down)

    html = _html(staff_client)

    found = _rows(html, "postgres-now")
    assert {title for title, text in found.items() if text == "unavailable"} == rows
    assert "unavailable" not in _section(html, "disk")
    assert "unavailable" not in _section(html, "valkey-now")
    assert SECRET not in html + caplog.text


def test_a_view_that_production_refuses_costs_its_rows_only(
    staff_client: Client,
) -> None:
    role = f"open_app_test_{uuid.uuid4().hex[:12]}"
    with connection.cursor() as cursor:
        cursor.execute(f'CREATE ROLE "{role}" NOLOGIN')
        cursor.execute(_grants_sql(role))
        cursor.execute("REVOKE SELECT ON pg_catalog.pg_stat_activity FROM PUBLIC")
        cursor.execute(f'SET LOCAL ROLE "{role}"')

    html = _html(staff_client)

    unavailable = {
        title
        for title, text in _rows(html, "postgres-now").items()
        if text == "unavailable"
    }
    assert unavailable == {
        "Connections in use",
        "Connections by state",
        "Longest open transaction",
    }
    for name in ("disk", "largest-tables-and-indexes", "valkey-now"):
        assert "unavailable" not in _section(html, name)


def test_the_estimate_and_the_size_fail_apart(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(stores, "database_size", _down)
        disk = _text(_section(_html(staff_client), "disk"))
        assert "unavailable" in disk
        assert "0 so far" in disk
    monkeypatch.setattr(services, "read_series", _down)
    disk = _text(_section(_html(staff_client), "disk"))
    assert "The estimate is unavailable." in disk
    assert "% used" in disk


def test_a_valkey_that_does_not_answer_is_not_asked_again(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []
    monkeypatch.setattr(stores, "_read_info", lambda: asked.append(1))
    monkeypatch.setattr(operations, "_read_heartbeat", _down)

    html = _html(staff_client)

    assert "unavailable" in _section(html, "valkey-now")
    assert "unavailable" not in _section(html, "postgres-now")
    assert not asked


# The status of the tab


def _find() -> Finding:
    [tab] = [tab for tab in TABS if tab.slug == "data-stores"]
    user: User = UserFactory.create(is_staff=True)
    found = tab.find(View(user, TimeRange.DAY))
    assert found is not None
    return found


def _set(monkeypatch: pytest.MonkeyPatch, what: str, share: float) -> None:
    if what == "disk":
        size = int(share / 100 * 10 * GIB) + 1
        monkeypatch.setattr(stores, "database_size", lambda: size)
    elif what == "connections":
        found = stores.PostgresSessions(int(share * 10), 1, 0, 0, 0, 0, 1000)
        monkeypatch.setattr(stores, "postgres_sessions", lambda: found)
    else:
        _tell(monkeypatch, used_memory=int(share * 1_000_000))


def test_stores_that_answer_are_ok(settings: Any, monkeypatch: Any) -> None:
    _set(monkeypatch, "disk", 41)
    monkeypatch.setattr(stores, "postgres_sessions", lambda: SESSIONS)

    found = _find()
    assert (found.status, found.runbook) == (Status.OK, "")
    assert found.reason == (
        "Postgres and Valkey answer. The database fills 41% of the disk."
    )

    settings.OPERATIONS_POSTGRES_DISK_GIB = None
    assert _find() == Finding(Status.OK, "Postgres and Valkey answer.")


@pytest.mark.parametrize(
    ("share", "status"),
    [
        (79.9, Status.OK),
        (80, Status.WARNING),
        (89.9, Status.WARNING),
        (90, Status.PROBLEM),
        (130, Status.PROBLEM),
    ],
)
@pytest.mark.parametrize("what", ["disk", "connections", "memory"])
def test_a_store_that_fills_up(
    monkeypatch: pytest.MonkeyPatch, what: str, share: float, status: Status
) -> None:
    monkeypatch.setattr(stores, "postgres_sessions", lambda: SESSIONS)
    _set(monkeypatch, what, share)

    found = _find()

    assert found.status is status
    if status is not Status.OK:
        assert what in found.reason
        assert f"{int(share)}%" in found.reason
        assert found.runbook == Runbook.DATA_STORES


@pytest.mark.parametrize(("minutes", "status"), [(60, Status.OK), (61, Status.WARNING)])
def test_a_transaction_that_stays_open(
    monkeypatch: pytest.MonkeyPatch, minutes: int, status: Status
) -> None:
    found = stores.PostgresSessions(3, 1, 1, 1, 0, minutes * 60, 22)
    monkeypatch.setattr(stores, "postgres_sessions", lambda: found)

    judged = _find()

    assert judged.status is status
    if status is Status.WARNING:
        assert "61 min" in judged.reason
        assert judged.runbook == Runbook.DATA_STORES


def test_the_most_serious_one_shows_first(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, "disk", 85)
    _set(monkeypatch, "connections", 82)
    found = _find()
    assert found.status is Status.WARNING
    assert "disk" in found.reason
    assert "connections" in found.reason

    _set(monkeypatch, "memory", 95)
    found = _find()
    assert found.status is Status.PROBLEM
    assert "memory" in found.reason
    assert "disk" not in found.reason


READS = ("database_size", "postgres_sessions", "_read_info")


@pytest.mark.parametrize("failed", READS)
def test_a_failed_read_hides_no_problem(
    monkeypatch: pytest.MonkeyPatch, failed: str
) -> None:
    for what in ("disk", "connections", "memory"):
        _set(monkeypatch, what, 95)
    monkeypatch.setattr(stores, failed, _down)
    assert _find().status is Status.PROBLEM

    for what in ("disk", "connections", "memory"):
        _set(monkeypatch, what, 10)
    monkeypatch.setattr(stores, failed, _down)
    assert _find().status is Status.UNAVAILABLE


def test_the_overview_reads_only_what_the_status_needs(
    staff_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def spy(name: str) -> Callable[[], Any]:
        def read() -> Any:
            asked.append(name)
            raise ConnectionError

        return read

    others = ("waiting_locks", "dead_rows", "relation_sizes", "last_cleanups")
    for name in others:
        monkeypatch.setattr(stores, name, spy(name))

    response = staff_client.get(reverse("admin:operations"))

    assert 'id="tile-data-stores"' in response.content.decode()
    assert not asked
