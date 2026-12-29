"""The scheduled tasks, workers, and runs on the Tasks tab (#807). Made-up
data only."""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from celery.schedules import crontab
from django.conf import settings as django_settings
from django.core.cache import cache
from django.template.loader import render_to_string

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import ChartKind, Status
from apps.operations import task_health
from apps.operations.dashboard import Finding, Runbook, ShownSection, View, draw_charts
from apps.operations.models import Sample
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from config import counters, operations, task_counters
from config.celery import HEARTBEAT_CACHE_KEY
from config.scheduled_jobs import failures_key, since_key
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
NOON = datetime(2026, 3, 9, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
SCHEDULE = django_settings.CELERY_BEAT_SCHEDULE
JOB = "replay-ratings"
REPLAY = "apps.ratings.tasks.replay_ratings"
PING = "config.ping"
SECRET = "made-up host and port"


@pytest.fixture(autouse=True)
def _set_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    monkeypatch.setattr(operations, "broker_queue_sizes", dict)
    monkeypatch.setattr(operations, "_worker_queues", lambda: (("default", "email"),))
    cache.set(HEARTBEAT_CACHE_KEY, NOW - 3 * MINUTE)


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True)
    return account


def _view(staff: User, time_range: TimeRange = TimeRange.DAY) -> View:
    return View(staff, time_range)


def _section(view: View, title: str) -> ShownSection:
    [tab] = [tab for tab in TABS if tab.slug == "tasks"]
    [found] = [one for one in tab.read_sections(view) if one.title == title]
    return found


def _html(view: View, title: str) -> str:
    section = _section(view, title)
    assert section.available
    html = render_to_string(section.template, {"section": section.context})
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _find(staff: User) -> Finding:
    [tab] = [tab for tab in TABS if tab.slug == "tasks"]
    found = tab.find(_view(staff))
    assert found is not None
    return found


def _down(*args: Any, **kwargs: Any) -> Any:
    raise ConnectionError(SECRET)


# When an entry runs


@pytest.mark.parametrize(
    ("schedule", "text"),
    [
        (crontab(), "every minute"),
        (crontab(minute="*/5"), "every 5 minutes"),
        (crontab(minute="3-59/5"), "every 5 minutes, from :03"),
        (crontab(minute="5-59/15"), "every 15 minutes, from :05"),
        (crontab(minute=5), "every hour at :05"),
        (crontab(hour=3, minute=0), "daily at 03:00 UTC"),
        (crontab(hour=5, minute=5, day_of_week=1), "cron: 5 5 * * 1"),
        (crontab(minute="1,2,30"), "cron: 1,2,30 * * * *"),
        (crontab(hour="3,4", minute=0), "cron: 0 3,4 * * *"),
        (crontab(hour=3, minute=0, day_of_month=1), "cron: 0 3 1 * *"),
    ],
)
def test_the_schedule_in_words(schedule: crontab, text: str) -> None:
    assert task_health.schedule_text(schedule) == text


# Scheduled tasks


def _jobs_ok() -> None:
    for name in SCHEDULE:
        cache.set(since_key(name), (NOW - 30 * timedelta(seconds=1), True))


def _rows(staff: User) -> dict[str, task_health.JobRow]:
    rows = _section(_view(staff), "Scheduled tasks").context["rows"]
    return {row.name: row for row in rows}


def test_every_entry_has_a_row_in_the_order_of_the_schedule(staff: User) -> None:
    _jobs_ok()

    assert list(_rows(staff)) == list(SCHEDULE)
    assert {(row.word, row.status) for row in _rows(staff).values()} == {
        ("OK", Status.OK)
    }


def test_the_entries_that_need_a_look_come_first(staff: User) -> None:
    _jobs_ok()
    cache.set(since_key("sweep-sessions"), (NOW - 3 * HOUR, True))
    cache.set(failures_key("sweep-club-invites"), 1)
    cache.set(since_key("sweep-notifications"), (NOW - MINUTE, False))
    cache.set(since_key(JOB), (NOW - 3 * HOUR, True))
    cache.set(failures_key(JOB), 4)

    rows = _rows(staff)

    assert [(r.name, r.word, r.status) for r in list(rows.values())[:5]] == [
        ("sweep-sessions", "Late", Status.PROBLEM),
        (JOB, "Failing", Status.PROBLEM),
        ("sweep-club-invites", "Failing", Status.WARNING),
        ("sweep-notifications", "Never ran", Status.UNAVAILABLE),
        ("expire-unconfirmed-matches", "OK", Status.OK),
    ]
    assert rows[JOB].failures == "4"
    assert rows["sweep-sessions"].failures == ""


def test_a_row_shows_the_starts_and_the_usual_run_time(
    staff: User, counter_store: CounterStore
) -> None:
    _jobs_ok()
    counter_store.hashes[task_counters.LAST_START] = {
        JOB: str(int((NOW - 10 * MINUTE).timestamp()))
    }
    for metric, value in (
        ("task_successes", 3),
        ("task_failures", 1),
        ("task_seconds", 50),
    ):
        Sample.objects.create(metric=metric, label=REPLAY, at=NOON - HOUR, value=value)

    row = _rows(staff)[JOB]

    assert row.runs == "every 15 minutes"
    assert row.last_start == "2026-03-09 11:52 UTC (10\xa0minutes ago)"
    assert row.last_success.startswith("2026-03-09 12:02 UTC")
    assert row.usual == "12.5 s"
    other = _rows(staff)["sweep-sessions"]
    assert (other.last_start, other.usual) == ("none known", "not known yet")


def test_a_job_without_a_success_says_since_when(staff: User) -> None:
    cache.set(since_key(JOB), (NOW - 10 * MINUTE, False))

    assert _rows(staff)[JOB].last_success == "none since 2026-03-09 11:52 UTC"
    assert _rows(staff)["sweep-sessions"].last_success == "none known"


def test_the_status_stays_when_the_counters_cannot_be_read(
    staff: User, counter_store: CounterStore
) -> None:
    _jobs_ok()
    counter_store.error = ConnectionError(SECRET)

    row = _rows(staff)[JOB]

    assert (row.word, row.last_start) == ("OK", "unavailable")


def test_with_valkey_down_nothing_waits_for_it_a_second_time(
    staff: User, monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    monkeypatch.setattr(operations, "_read_heartbeat", _down)
    monkeypatch.setattr(cache, "get_many", lambda keys: pytest.fail("asked again"))

    view = _view(staff)

    assert not _section(view, "Scheduled tasks").available
    assert not _section(view, "Running now").available
    assert counter_store.calls == 0


# The status of the tab


def test_a_late_entry_is_a_problem_that_names_it(staff: User) -> None:
    _jobs_ok()
    cache.set(since_key(JOB), (NOW - 3 * HOUR, True))

    assert _find(staff) == Finding(
        Status.PROBLEM,
        f"Late or failing scheduled tasks: {JOB}.",
        Runbook.SCHEDULED_JOB,
    )


def test_many_late_entries_are_counted(staff: User) -> None:
    for name in SCHEDULE:
        cache.set(since_key(name), (NOW - 60 * 24 * HOUR, True))
    first = ", ".join(list(SCHEDULE)[:3])

    assert _find(staff).reason == (
        f"Late or failing scheduled tasks: {first}, and {len(SCHEDULE) - 3} more."
    )


def test_a_failure_in_the_grace_time_is_a_warning(staff: User) -> None:
    _jobs_ok()
    cache.set(failures_key(JOB), 1)

    assert _find(staff) == Finding(
        Status.WARNING,
        f"The last run failed: {JOB}.",
        Runbook.SCHEDULED_JOB,
    )


def test_a_failed_read_does_not_hide_a_late_entry(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache.set(since_key(JOB), (NOW - 3 * HOUR, True))
    monkeypatch.setattr("apps.operations.services.read_latest", _down)

    assert _find(staff).status is Status.PROBLEM


def test_statuses_that_cannot_be_read_are_not_ok(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("config.scheduled_jobs.job_statuses", _down)

    assert _find(staff).status is Status.UNAVAILABLE


def test_a_late_heartbeat_comes_before_the_late_entries(staff: User) -> None:
    """Beat or the worker is down, and that is the one thing to look at."""
    cache.set(HEARTBEAT_CACHE_KEY, NOW - HOUR)
    cache.set(since_key(JOB), (NOW - 3 * HOUR, True))

    assert "heartbeat" in _find(staff).reason


# Workers


def test_the_workers_have_numbers_and_no_names(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        operations, "_worker_queues", lambda: (("default", "email"), ("ratings",))
    )

    text = _html(_view(staff), "Workers")

    assert "Worker 1 default, email" in text
    assert "Worker 2 ratings" in text
    assert "Workers checked at 12:02 UTC" in text


def test_no_worker_answers(staff: User, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operations, "_worker_queues", tuple)

    assert "No worker answered" in _html(_view(staff), "Workers")


def test_one_page_load_asks_the_workers_once(
    staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def ask() -> tuple[tuple[str, ...], ...]:
        calls.append(1)
        return (("default",),)

    monkeypatch.setattr(operations, "_worker_queues", ask)
    view = _view(staff)

    assert "Worker 1" in _html(view, "Workers")
    assert "default" in _html(view, "Queues")
    refresh = View(staff, TimeRange.DAY, background=True)
    assert "Worker 1" in _html(refresh, "Workers")
    assert calls == [1]


# Running now


def _running(store: CounterStore, field: str, task: str, ago: timedelta) -> None:
    store.hashes.setdefault(task_counters.RUNNING, {})[field] = (
        f"{task}|{int((NOW - ago).timestamp() * 1000)}"
    )


def _alive(store: CounterStore, worker: str, ago: timedelta) -> None:
    store.hashes.setdefault(task_counters.WORKERS, {})[worker] = str(
        int((NOW - ago).timestamp())
    )


def test_a_long_replay_runs_and_a_run_of_a_gone_worker_never_finished(
    staff: User, counter_store: CounterStore
) -> None:
    _running(counter_store, "alive:0", REPLAY, 25 * MINUTE)
    _alive(counter_store, "alive", timedelta(seconds=20))
    _running(counter_store, "gone:0", PING, 10 * MINUTE)
    _alive(counter_store, "gone", 9 * MINUTE)

    text = _html(_view(staff), "Running now")

    assert f"{REPLAY} 2026-03-09 11:37 UTC Running for 25 minutes" in text
    assert f"{PING} 2026-03-09 11:52 UTC Never finished" in text
    assert "alive" not in text
    assert "gone" not in text


def test_nothing_runs(staff: User) -> None:
    text = _html(_view(staff), "Running now")

    assert "No task is running." in text
    assert "never finished" not in text


def test_the_runs_that_never_finished_stay_for_a_week(
    staff: User, counter_store: CounterStore
) -> None:
    counter_store.hashes[task_counters.LAST_UNFINISHED] = {
        PING: str(int((NOW - 2 * HOUR).timestamp())),
        REPLAY: str(int((NOW - 8 * 24 * HOUR).timestamp())),
        "made up": "5",
    }

    text = _html(_view(staff), "Running now")

    assert f"{PING} (lost around 2026-03-09 10:02 UTC)" in text
    assert REPLAY not in text
    assert "made up" not in text


# Task runs


def _count(store: CounterStore, at: datetime, **counts: int) -> None:
    store.hashes[counters.window_key("worker", at.timestamp())] = {
        name.replace("__", f":{PING}"): str(count) for name, count in counts.items()
    }


def _stored(metric: str, value: float, at: datetime, label: str = PING) -> None:
    Sample.objects.create(metric=metric, label=label, at=at, value=value)


@pytest.fixture
def _runs(counter_store: CounterStore) -> None:
    """One stored hour, and what was counted since."""
    for end, value in (
        ("succeeded", 4),
        ("failed", 0),
        ("retried", 0),
        ("unfinished", 0),
    ):
        _stored("tasks_ended", value, NOON - 2 * HOUR, end)
    _stored("task_starts", 5, NOON - 2 * HOUR)
    _stored("task_successes", 4, NOON - 2 * HOUR)
    _stored("task_seconds", 6, NOON - 2 * HOUR)
    # In the stored hour: already in the rows above.
    _count(counter_store, NOON - 2 * HOUR, started__=5, succeeded__=4, ms__=6000)
    _count(counter_store, NOON - HOUR, started__=1, failed__=1, ms__=4000)
    _count(counter_store, NOON, started__=1, unfinished__=1)


@pytest.mark.usefixtures("_runs")
def test_the_stored_hours_and_the_newest_counts_add_up(staff: User) -> None:
    [row] = _section(_view(staff), "Task runs").context["rows"]

    assert row.name == PING
    assert row.counts == ("7", "4", "1", "0", "1")
    # 10 seconds in 5 runs that ended.
    assert row.average == "2 s"


@pytest.mark.usefixtures("_runs")
def test_13_months_hold_whole_days_only(staff: User) -> None:
    section = _section(_view(staff, TimeRange.YEAR), "Task runs")

    assert section.context["rows"] == []
    assert "Today is not in it." in _html(_view(staff, TimeRange.YEAR), "Task runs")


@pytest.mark.usefixtures("_runs")
def test_without_the_counters_the_stored_hours_show(
    staff: User, counter_store: CounterStore
) -> None:
    counter_store.error = ConnectionError(SECRET)

    view = _view(staff)
    [row] = _section(view, "Task runs").context["rows"]

    assert row.counts == ("5", "4", "0", "0", "0")
    assert "The newest runs are unavailable" in _html(view, "Task runs")


def test_the_ten_longest_average_run_times(staff: User) -> None:
    for number, task in enumerate(task_counters.TASK_NAMES[:12], start=1):
        _stored("task_successes", 2, NOON - HOUR, task)
        _stored("task_seconds", number * 2, NOON - HOUR, task)

    chart = _section(_view(staff), "Task runs").context["longest"]

    assert [row.value for row in chart.ranked] == list(range(12, 2, -1))


# Failures by task and day


def test_only_tasks_that_failed_have_a_row(
    staff: User, counter_store: CounterStore
) -> None:
    yesterday = NOON - 24 * HOUR
    for at in (NOON - HOUR, yesterday):
        _stored("tasks_ended", 0, at, "failed")
    _stored("task_failures", 2, yesterday)
    _stored("task_starts", 9, yesterday, REPLAY)
    _count(counter_store, NOON, started__=1, failed__=3)

    chart = _section(_view(staff, TimeRange.WEEK), "Failures by task and day").context[
        "chart"
    ]

    [series] = chart.series
    assert series.label == PING
    assert len(series.points) == 30
    values = {point.at.date(): point.value for point in series.points}
    assert values[date(2026, 3, 9)] == 3
    assert values[date(2026, 3, 8)] == 2
    # Nothing was counted at all that day, so nothing is known.
    assert values[date(2026, 3, 7)] is None


def test_no_failure_at_all(staff: User) -> None:
    _stored("tasks_ended", 0, NOON - HOUR, "failed")

    text = _html(_view(staff), "Failures by task and day")

    assert "No task failed in the last 30 days." in text


def test_nothing_counted_yet_is_not_no_failure(staff: User) -> None:
    text = _html(_view(staff), "Failures by task and day")

    assert "No data yet" in text


def test_the_ends_of_runs_are_stacked_bars(staff: User) -> None:
    _stored("tasks_ended", 3, NOON - HOUR, "succeeded")
    [tab] = [tab for tab in TABS if tab.slug == "tasks"]

    charts = {chart.id: chart for chart in draw_charts(tab.charts, _view(staff))}

    assert charts["tasks-ended"].kind is ChartKind.STACKED_BARS
    assert len(charts["tasks-ended"].series) == 4
    assert charts["queue-length"].kind is ChartKind.LINE


# How much one page asks


def test_the_overview_asks_little_and_the_tab_a_bounded_amount(
    staff: User, counter_store: CounterStore, django_assert_max_num_queries: Any
) -> None:
    _jobs_ok()
    [tab] = [tab for tab in TABS if tab.slug == "tasks"]

    # The newest samples, in a transaction of its own.
    with django_assert_max_num_queries(4):
        tab.find(_view(staff))
    assert counter_store.calls == 0

    with django_assert_max_num_queries(20):
        tab.read_sections(_view(staff))
    assert counter_store.calls == 1
