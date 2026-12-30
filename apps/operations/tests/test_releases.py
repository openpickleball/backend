"""Storing which release runs, and reading it back (#817, ADR 0165: OD2,
OD11 to OD13). Made-up data only."""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib import admin
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.charts.components import Marker
from apps.operations import releases
from apps.operations.models import BadRelease, ReleaseKind, ReleaseMarker
from apps.operations.releases import (
    delete_old_markers,
    release_markers,
    report_release,
    running_release,
)

pytestmark = pytest.mark.django_db

A = "a1" * 20
B = "b2" * 20
NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
WEB, WORKER = ReleaseKind.WEB, ReleaseKind.WORKER
GOOD = [A, "abc1234", "1.2.3", "v1.2.3", "0.4", "1.2.0rc1", "v2.0b3"]
BAD = [
    "",
    "latest",
    "player@example.com",
    "https://example.com/1.2.3",
    "with space",
    "abc123",
    "a" * 41,
    A.upper(),
    f"{A}\n",
    "1.2.3\n",
    "1",
    "1.2.3-local",
    # Shaped like a version, but an address (OD3).
    "203.0.113.77",
    "1" * 30 + "." + "1" * 30,
]


@pytest.fixture
def new_process(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Forget what this process reported, as a new process has not yet."""

    def start() -> None:
        monkeypatch.setattr(releases, "_compared", {})
        monkeypatch.setattr(releases, "_not_before", {})

    start()
    return start


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The monotonic clock of the process."""
    now = [1000.0]
    monkeypatch.setattr(releases, "_monotonic", lambda: now[0])
    return now


def _marker(at: datetime, value: str = A, kind: ReleaseKind = WEB) -> ReleaseMarker:
    return ReleaseMarker.objects.create(kind=kind, value=value, at=at)


def _values(kind: ReleaseKind = WEB) -> list[str]:
    rows = ReleaseMarker.objects.filter(kind=kind).order_by("at")
    return list(rows.values_list("value", flat=True))


# What the table refuses


@pytest.mark.parametrize("value", GOOD)
def test_od12_a_commit_or_a_version_is_stored(value: str) -> None:
    _marker(NOW, value)

    assert _values() == [value]


@pytest.mark.parametrize("value", BAD)
def test_od12_the_model_refuses_any_other_text(value: str) -> None:
    row = ReleaseMarker(kind=WEB, value=value, at=NOW)

    with pytest.raises(BadRelease):
        row.save()
    with pytest.raises(BadRelease):
        ReleaseMarker.objects.bulk_create(iter([row]), ignore_conflicts=True)
    assert not ReleaseMarker.objects.exists()


@pytest.mark.parametrize(
    ("kind", "value"),
    [("web", value) for value in BAD if len(value) <= 40]
    + [("beat", A), ("", A), ("web\n", A)],
)
def test_od12_the_database_refuses_any_other_text(kind: str, value: str) -> None:
    with (
        pytest.raises(IntegrityError),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO operations_releasemarker (kind, value, at)"
            " VALUES (%s, %s, '2026-12-29T12:00Z')",
            [kind, value],
        )


def test_a_kind_has_one_marker_at_a_time() -> None:
    _marker(NOW)
    _marker(NOW, kind=WORKER)

    with pytest.raises(IntegrityError), transaction.atomic():
        _marker(NOW, B)


def test_od11_the_table_stands_alone() -> None:
    assert not any(field.is_relation for field in ReleaseMarker._meta.get_fields())
    assert not admin.site.is_registered(ReleaseMarker)


def test_a_marker_names_its_kind_value_and_time() -> None:
    assert str(_marker(NOW, "1.2.3")) == "web 1.2.3 2026-12-29T12:00:00+00:00"


# The running release


@pytest.mark.parametrize("value", GOOD)
def test_the_running_release_comes_from_the_settings(settings: Any, value: str) -> None:
    settings.SENTRY_RELEASE = value

    assert running_release() == value


@pytest.mark.parametrize("value", [None, *BAD])
def test_a_release_of_another_shape_is_not_known(
    settings: Any, new_process: Any, value: str | None
) -> None:
    settings.SENTRY_RELEASE = value

    assert running_release() is None
    with CaptureQueriesContext(connection) as queries:
        report_release(WEB)
    assert not queries.captured_queries


# Reporting it


def test_a_release_is_stored_once_however_many_processes_start(
    settings: Any, new_process: Any
) -> None:
    settings.SENTRY_RELEASE = A
    before = datetime.now(UTC)
    for _ in range(3):
        report_release(WEB)
        new_process()

    [row] = ReleaseMarker.objects.all()
    assert (row.kind, row.value) == ("web", A)
    assert before <= row.at <= datetime.now(UTC)


def test_a_change_and_a_rollback_are_each_stored(
    settings: Any, new_process: Any
) -> None:
    for value in (A, B, A):
        settings.SENTRY_RELEASE = value
        new_process()
        report_release(WEB)

    assert _values() == [A, B, A]


def test_the_web_and_the_worker_are_apart(settings: Any, new_process: Any) -> None:
    settings.SENTRY_RELEASE = A

    report_release(WEB)
    report_release(WORKER)

    assert (_values(WEB), _values(WORKER)) == ([A], [A])


def test_a_process_compares_again_after_4_minutes(
    settings: Any, new_process: Any, clock: list[float]
) -> None:
    """Under the 5 minutes between two samples, so the worker skips none."""
    settings.SENTRY_RELEASE = A
    report_release(WEB)

    clock[0] += 239
    with CaptureQueriesContext(connection) as queries:
        report_release(WEB)
    assert not queries.captured_queries

    clock[0] += 1
    with CaptureQueriesContext(connection) as queries:
        report_release(WEB)
    assert "operations_releasemarker" in str(queries.captured_queries)
    # Nothing has changed, so nobody needs the lock.
    assert "advisory" not in str(queries.captured_queries)
    assert _values() == [A]


@pytest.mark.parametrize(("minutes", "expected"), [(14, [A, B]), (15, [A, B, A])])
def test_a_process_that_has_compared_leaves_a_new_marker_alone(
    settings: Any,
    new_process: Any,
    clock: list[float],
    minutes: int,
    expected: list[str],
) -> None:
    """During a deploy both releases run, and must not take turns."""
    settings.SENTRY_RELEASE = A
    report_release(WEB)
    now = timezone.now()
    ReleaseMarker.objects.update(at=now - timedelta(hours=1))
    _marker(now - timedelta(minutes=minutes), B)

    clock[0] += 240
    report_release(WEB)

    assert _values() == expected


def test_a_failure_is_logged_by_class_and_tried_again_after_a_pause(
    settings: Any,
    new_process: Any,
    clock: list[float],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.SENTRY_RELEASE = A
    _marker(timezone.now() - MINUTE, B)
    calls = []
    store = releases._store_change

    def fail(kind: str, value: str, *, first: bool) -> bool:
        calls.append(kind)
        raise RuntimeError("made-up host and port")

    monkeypatch.setattr(releases, "_store_change", fail)
    with caplog.at_level(logging.DEBUG, logger="apps.operations"):
        report_release(WEB)
        clock[0] += 29
        report_release(WEB)

    assert calls == ["web"]
    [line] = caplog.records
    assert "RuntimeError" in line.getMessage()
    assert line.exc_info is None
    assert "made-up host" not in caplog.text

    monkeypatch.setattr(releases, "_store_change", store)
    clock[0] += 1
    report_release(WEB)
    # Still by the rule of a first report, which replaces a new marker too.
    assert _values() == [B, A]


def test_the_soft_time_limit_of_a_task_goes_through(
    settings: Any, new_process: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Caught, the task would run into the hard limit."""
    settings.SENTRY_RELEASE = A

    def out_of_time(kind: str, value: str, *, first: bool) -> bool:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(releases, "_store_change", out_of_time)

    with pytest.raises(SoftTimeLimitExceeded):
        report_release(WORKER)


def test_each_query_of_a_report_has_half_a_second(
    settings: Any, new_process: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.SENTRY_RELEASE = A
    seen = []

    def show(kind: ReleaseKind) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            seen.append(cursor.fetchone())

    monkeypatch.setattr(releases, "newest_marker", show)
    report_release(WEB)

    # Before the lock and under it.
    assert seen == [("500ms",), ("500ms",)]


def _in_another_process(act: Callable[[], None]) -> None:
    """Run ``act`` on a connection of its own, until it ends."""

    def run() -> None:
        try:
            act()
        finally:
            connection.close()

    other = threading.Thread(target=run)
    other.start()
    other.join(timeout=20)
    assert not other.is_alive()


@pytest.mark.django_db(transaction=True)
def test_two_processes_that_start_together_store_one_marker(
    settings: Any, new_process: Any, clock: list[float], caplog: Any
) -> None:
    settings.SENTRY_RELEASE = A
    _marker(timezone.now() - MINUTE, B)

    with transaction.atomic():
        # It holds the lock until the transaction ends.
        report_release(WEB)
        new_process()
        _in_another_process(lambda: report_release(WEB))
        # The other one did not compare, and says nothing about a failure.
        assert not releases._compared
        assert not caplog.records
    assert _values() == [B, A]

    clock[0] += 30
    report_release(WEB)
    assert releases._compared
    assert _values() == [B, A]


@pytest.mark.django_db(transaction=True)
def test_a_first_try_without_the_lock_is_followed_by_a_first_try(
    settings: Any, new_process: Any, clock: list[float]
) -> None:
    """The next one also replaces a marker of a minute ago."""
    settings.SENTRY_RELEASE = A
    _marker(timezone.now() - MINUTE, B)
    with transaction.atomic():
        report_release(WEB)
        new_process()
        _in_another_process(lambda: report_release(WEB))
        transaction.set_rollback(True)
    assert _values() == [B]

    clock[0] += 29
    report_release(WEB)
    assert _values() == [B]
    clock[0] += 1
    report_release(WEB)
    assert _values() == [B, A]


@pytest.mark.django_db(transaction=True)
def test_the_web_and_the_worker_do_not_share_a_lock(
    settings: Any, new_process: Any
) -> None:
    settings.SENTRY_RELEASE = A

    with transaction.atomic():
        report_release(WEB)
        _in_another_process(lambda: report_release(WORKER))

    assert (_values(WEB), _values(WORKER)) == ([A], [A])


@pytest.mark.django_db(transaction=True)
def test_two_processes_that_saw_the_same_old_marker_store_one(
    settings: Any,
    new_process: Any,
    clock: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second one stores between the first look and the lock."""
    settings.SENTRY_RELEASE = A
    report_release(WEB)
    now = timezone.now()
    ReleaseMarker.objects.update(at=now - timedelta(hours=1))
    _marker(now - timedelta(minutes=16), B)
    clock[0] += 240
    read = releases.newest_marker
    looks = []

    def look(kind: ReleaseKind) -> ReleaseMarker | None:
        found = read(kind)
        looks.append(found)
        if len(looks) == 1:
            _in_another_process(lambda: report_release(WEB))
        return found

    monkeypatch.setattr(releases, "newest_marker", look)
    report_release(WEB)

    # Two looks of each process: the first ones saw the same marker.
    assert [found.value for found in looks if found] == [B, B, B, A]
    assert _values() == [A, B, A]


# Reading and deleting


def test_a_chart_gets_the_releases_of_the_web_from_a_time_on() -> None:
    _marker(NOW - timedelta(days=9), "1.0.0")
    _marker(NOW - timedelta(days=2), "1.1.0")
    _marker(NOW - timedelta(days=1), A)
    # One deploy moves both, and two lines would lie on each other.
    _marker(NOW - timedelta(days=1), A, WORKER)

    assert release_markers(NOW - timedelta(days=2)) == (
        Marker(NOW - timedelta(days=2), "Release 1.1.0"),
        Marker(NOW - timedelta(days=1), "Release a1a1a1a"),
    )


def test_od13_old_markers_go_but_never_the_newest_of_a_kind() -> None:
    old, limit = NOW - timedelta(days=398), NOW - timedelta(days=397)
    _marker(old - timedelta(days=1), A)
    _marker(old, B)
    _marker(limit, A)
    _marker(old - timedelta(days=9), A, WORKER)
    _marker(old, B, WORKER)

    delete_old_markers(NOW)

    assert (_values(WEB), _values(WORKER)) == ([A], [B])
