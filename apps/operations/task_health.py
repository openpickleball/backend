"""What the Tasks tab shows about schedules, workers, and runs (#807).

Three sources (ADR 0165):

- the times and failures that the scheduled job alert stores, judged by the
  same rules (``config.scheduled_jobs``, ADR 0169);
- the counters of the worker (``config.task_counters``), which live for 6
  hours in Valkey. One read of them serves the whole page;
- the stored samples of the same counts, for everything older.

Nothing here names a worker's host, an argument, or an error (OD3). When
the heartbeat's read shows that Valkey does not answer, no part waits for
it a second time.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.utils.timesince import timesince

from apps.charts.components import (
    CategoryHeatmap,
    ChartSeries,
    Point,
    RankingChart,
    RankingRow,
    Status,
    Unit,
    value_text,
)
from apps.operations import registry
from apps.operations.collectors import (
    TASK_COUNTS,
    TASK_FAILURES,
    TASK_SECONDS,
    TASKS_ENDED,
)
from apps.operations.dashboard import (
    Kept,
    Unavailable,
    View,
    kept_check,
    time_text,
)
from config import counters, operations, scheduled_jobs, task_counters
from config.counters import WINDOW_SECONDS
from config.scheduled_jobs import JobState, JobStatus
from config.task_counters import EntryState

if TYPE_CHECKING:
    from apps.operations.services import TimeRange

HEATMAP_DAYS: Final = 30
LONGEST_SHOWN: Final = 10
_HOUR: Final = timedelta(hours=1)
_WEEK: Final = timedelta(days=7)


# The counters


@dataclass(frozen=True, slots=True)
class Counted:
    """What Valkey holds now. ``recent`` has the hours without a sample yet,
    or None when it is not known which those are."""

    running: list[task_counters.Entry]
    workers: dict[str, float]
    last_start: dict[str, float]
    last_unfinished: dict[str, float]
    recent: dict[datetime, dict[str, int]] | None


def counted(view: View) -> Counted:
    """The page's one read of the counters."""
    from apps.operations import services

    if not view.cache_answers:
        raise Unavailable
    # An older hour is stored already or stays a gap, here as in the charts.
    first = services.first_known_step(view.now, _HOUR)
    stored = view.check("stored_task_hours", lambda: _stored_hours(first))
    starts = (
        []
        if stored.value is None
        else [
            at
            for n in range((view.now - first) // timedelta(seconds=WINDOW_SECONDS) + 1)
            if registry.floor(
                at := first + timedelta(seconds=n * WINDOW_SECONDS), _HOUR
            )
            not in stored.value
        ]
    )

    def read() -> Counted:
        running, workers, last_start, last_unfinished, *windows = counters.read(
            [
                ("HGETALL", task_counters.RUNNING),
                ("HGETALL", task_counters.WORKERS),
                ("HGETALL", task_counters.LAST_START),
                ("HGETALL", task_counters.LAST_UNFINISHED),
                *(
                    ("HGETALL", counters.window_key("worker", at.timestamp()))
                    for at in starts
                ),
            ]
        )
        recent = {
            at: {name: int(n) for name, n in window.items()}
            for at, window in zip(starts, windows, strict=True)
            if window
        }
        return Counted(
            task_counters.entries(running),
            task_counters.times(workers),
            task_counters.times(last_start),
            task_counters.times(last_unfinished),
            recent if stored.ok else None,
        )

    return view.need("task_counters", read, database=False)


def _stored_hours(since: datetime) -> set[datetime]:
    from apps.operations import services

    return services.read_times(TASKS_ENDED.name, since)


def _recent(view: View) -> dict[datetime, dict[str, int]] | None:
    """The newest counts, which no sample holds yet. None when unavailable."""
    try:
        return counted(view).recent
    except Unavailable:
        return None


def _totals(view: View, time_range: "TimeRange") -> defaultdict[tuple[str, str], float]:
    """The stored number of each task by metric, over ``time_range``."""
    from apps.operations import services

    names = [metric.name for metric, _ in TASK_COUNTS] + [TASK_SECONDS.name]
    found: dict[tuple[str, str], float] = view.need(
        f"task_totals_{time_range.slug}",
        lambda: services.read_totals(names, time_range),
    )
    return defaultdict(float, found)


def _average(totals: Mapping[tuple[str, str], float], task: str) -> float | None:
    """The run time of a run that ended, or None without one."""
    ended = sum(
        totals.get((metric.name, task), 0)
        for metric, counter in TASK_COUNTS
        if counter in ("succeeded", "failed", "retried")
    )
    return totals.get((TASK_SECONDS.name, task), 0) / ended if ended else None


# Scheduled tasks


def schedule_text(schedule: Any) -> str:
    """When a crontab runs, in words, or as cron writes it.

    Celery keeps the parts as written only in these attributes, which its
    own ``repr`` reads.
    """
    minute, hour, day, month, weekday = (
        str(part)
        for part in (
            schedule._orig_minute,
            schedule._orig_hour,
            schedule._orig_day_of_month,
            schedule._orig_month_of_year,
            schedule._orig_day_of_week,
        )
    )
    if (day, month, weekday) == ("*", "*", "*"):
        if (minute, hour) == ("*", "*"):
            return "every minute"
        every = re.fullmatch(r"(?:\*|(\d+)-59)/(\d+)", minute)
        # Only a divisor of 60 has the same wait over the end of an hour.
        if hour == "*" and every and 60 % int(every[2]) == 0:
            start = int(every[1] or 0)
            text = f"every {every[2]} minutes"
            return f"{text}, from :{start:02}" if start else text
        if hour == "*" and minute.isdecimal():
            return f"every hour at :{int(minute):02}"
        if hour.isdecimal() and minute.isdecimal():
            return f"daily at {int(hour):02}:{int(minute):02} UTC"
    return f"cron: {minute} {hour} {day} {month} {weekday}"


def job_statuses(view: View) -> list[JobStatus]:
    """Every entry by the rules of the alert. The tab's judge asks too."""
    if not view.cache_answers:
        raise Unavailable
    return view.need(
        "scheduled_jobs",
        lambda: scheduled_jobs.job_statuses(view.now),
        database=False,
    )


@dataclass(frozen=True, slots=True)
class JobRow:
    name: str
    runs: str
    last_start: str
    last_success: str
    usual: str
    # How many runs failed since the last success, or nothing.
    failures: str
    word: str
    status: Status


_WORDS: Final = {
    JobState.OK: "OK",
    JobState.LATE: "Late",
    JobState.FAILING: "Failing",
    JobState.NEVER_RAN: "Never ran",
}
# The order of the rows.
_URGENCY: Final = (Status.PROBLEM, Status.WARNING, Status.UNAVAILABLE, Status.OK)


def _job_status(job: JobStatus) -> Status:
    if job.overdue:
        return Status.PROBLEM
    if job.state is JobState.FAILING:
        return Status.WARNING
    # Nothing is wrong yet, and nothing is known to work.
    return Status.UNAVAILABLE if job.state is JobState.NEVER_RAN else Status.OK


def scheduled_tasks(view: View) -> dict[str, Any]:
    """Each entry of the schedule. Those that need a look come first."""
    from apps.operations.services import TimeRange

    jobs = job_statuses(view)
    try:
        starts: dict[str, float] | None = counted(view).last_start
    except Unavailable:
        starts = None
    try:
        totals: Mapping[tuple[str, str], float] | None = _totals(view, TimeRange.WEEK)
    except Unavailable:
        totals = None
    rows = [_job_row(job, starts, totals, view) for job in jobs]
    return {"rows": sorted(rows, key=lambda row: _URGENCY.index(row.status))}


def _job_row(
    job: JobStatus,
    starts: Mapping[str, float] | None,
    totals: Mapping[tuple[str, str], float] | None,
    view: View,
) -> JobRow:
    entry: dict[str, Any] = settings.CELERY_BEAT_SCHEDULE[job.name]
    if starts is None:
        last_start = "unavailable"
    else:
        started = starts.get(job.name)
        at = None if started is None else datetime.fromtimestamp(started, UTC)
        last_start = time_text(at, view, none="none known")
    if job.succeeded or job.since is None:
        last_success = time_text(job.since, view, none="none known")
    else:
        last_success = f"none since {job.since:%Y-%m-%d %H:%M} UTC"
    if totals is None:
        usual = "unavailable"
    else:
        average = _average(totals, entry["task"])
        usual = "not known yet" if average is None else _seconds_text(average)
    return JobRow(
        name=job.name,
        runs=schedule_text(entry["schedule"]),
        last_start=last_start,
        last_success=last_success,
        usual=usual,
        failures=f"{job.failures:,}" if job.failures else "",
        word=_WORDS[job.state],
        status=_job_status(job),
    )


def _seconds_text(seconds: float) -> str:
    return value_text(Unit.SECONDS, seconds)


# Workers


def worker_queues(view: View) -> Kept[tuple[tuple[str, ...], ...]]:
    """The queues of each worker that answered. Two sections show it."""
    return kept_check(view, "worker_queues", operations._worker_queues, database=False)


def workers(view: View) -> dict[str, Any]:
    kept = worker_queues(view)
    if not kept.ok:
        raise Unavailable
    return {
        "rows": [", ".join(queues) or "none" for queues in kept.value or ()],
        "checked_at": kept.checked_at,
    }


# Runs


@dataclass(frozen=True, slots=True)
class RunningRow:
    task: str
    started: str
    state: str


def running_now(view: View) -> dict[str, Any]:
    """The runs that started and did not end, and the lost ones of a week."""
    found = counted(view)
    now = view.now.timestamp()
    rows = []
    for entry in sorted(found.running, key=lambda entry: entry.started):
        state = task_counters.entry_state(entry, found.workers, now)
        if state is EntryState.LEFT_BEHIND:
            continue
        started = datetime.fromtimestamp(entry.started, UTC)
        rows.append(
            RunningRow(
                entry.label,
                f"{started:%Y-%m-%d %H:%M} UTC",
                "Never finished"
                if state is EntryState.LOST
                else f"Running for {timesince(started, view.now)}",
            )
        )
    since = (view.now - _WEEK).timestamp()
    unfinished = [
        (task, datetime.fromtimestamp(at, UTC))
        for task, at in sorted(
            found.last_unfinished.items(), key=lambda pair: pair[1], reverse=True
        )
        if task in task_counters.LABELS and at >= since
    ]
    return {
        "rows": rows,
        "unfinished": [
            f"{task} (lost around {at:%Y-%m-%d %H:%M} UTC)" for task, at in unfinished
        ],
    }


@dataclass(frozen=True, slots=True)
class RunsRow:
    name: str
    # Started, succeeded, failed, retried, and never finished.
    counts: tuple[str, ...]
    average: str


def task_runs(view: View) -> dict[str, Any]:
    """What each task did in the page's time range."""
    from apps.operations.services import TimeRange

    totals = _totals(view, view.time_range)
    whole_days = view.time_range is TimeRange.YEAR
    recent = {} if whole_days else _recent(view)
    for window in (recent or {}).values():
        for task in task_counters.LABELS:
            for metric, counter in TASK_COUNTS:
                totals[metric.name, task] += window.get(f"{counter}:{task}", 0)
            totals[TASK_SECONDS.name, task] += window.get(f"ms:{task}", 0) / 1000
    averages = {task: _average(totals, task) for task in task_counters.LABELS}
    rows = []
    for task in task_counters.LABELS:
        counts = [totals[metric.name, task] for metric, _ in TASK_COUNTS]
        average = averages[task]
        if any(counts):
            rows.append(
                RunsRow(
                    task,
                    tuple(f"{count:,.0f}" for count in counts),
                    "" if average is None else _seconds_text(average),
                )
            )
    longest = sorted(
        ((average, task) for task, average in averages.items() if average is not None),
        reverse=True,
    )[:LONGEST_SHOWN]
    return {
        "rows": rows,
        "whole_days": whole_days,
        "newest_missing": recent is None,
        "longest": RankingChart(
            id="longest-tasks",
            title="Longest average run times",
            unit=Unit.SECONDS,
            x_label="Average run time",
            ranked=[RankingRow(task, average) for average, task in longest],
        ),
    }


# Failures


@dataclass(slots=True)
class _Days:
    # The UTC days that anything was counted on.
    known: set[date] = field(default_factory=set)
    failures: Counter[tuple[str, date]] = field(default_factory=Counter)


def _stored_days() -> _Days:
    from apps.operations import services

    found = _Days(
        {day for _, day in services.read_days(TASKS_ENDED.name, HEATMAP_DAYS)}
    )
    for key, count in services.read_days(TASK_FAILURES.name, HEATMAP_DAYS).items():
        found.failures[key] += int(count)
    return found


def failures_by_day(view: View) -> dict[str, Any]:
    """The tasks that failed in the last 30 days, whatever the range is."""
    stored = view.need("task_failure_days", _stored_days)
    known, failures = set(stored.known), Counter(stored.failures)
    recent = _recent(view)
    for at, window in (recent or {}).items():
        known.add(at.date())
        for task in task_counters.LABELS:
            if count := window.get(f"failed:{task}", 0):
                failures[task, at.date()] += count
    today = view.now.astimezone(UTC).date()
    days = [today - timedelta(days=n) for n in reversed(range(HEATMAP_DAYS))]
    failed = {task for (task, day), count in failures.items() if count and day in days}
    return {
        "newest_missing": recent is None,
        "none_failed": bool(known.intersection(days)) and not failed,
        "chart": CategoryHeatmap(
            id="failures-by-task",
            title=f"Failed runs in the last {HEATMAP_DAYS} days",
            unit=Unit.COUNT,
            name_label="Task",
            series=[
                ChartSeries(
                    task,
                    tuple(
                        Point(
                            datetime.combine(day, time(0), UTC),
                            failures[task, day] if day in known else None,
                        )
                        for day in days
                    ),
                )
                for task in task_counters.LABELS
                if task in failed
            ],
        ),
    }
