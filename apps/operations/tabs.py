"""The tabs of the Operations dashboard (#806, ADR 0165).

``TABS`` is the whole list, in the order the pages show it. The overview
is built from it: a tile for each tab, and each chart that says
``on_overview``. ``docs/operations-dashboard.md`` shows how to add a tab,
a fact, a section, or a chart.

A part names who may see it, as ``registry.Metric.seen_by`` does (OD26).
A judge takes its limits from ``apps.operations.thresholds``, or from the
function behind the public status page.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Final

from django.conf import settings
from django.urls import reverse
from django.utils.timesince import timesince

from apps.charts.components import ChartKind, Status, Threshold
from apps.emails.status import email_status
from apps.operations import (
    data_stores,
    release_tab,
    request_health,
    security_tab,
    service_health,
    task_health,
)
from apps.operations.collectors import (
    EMAILS_WAITING,
    OLDEST_EMAIL_AGE,
    POSTGRES_CONNECTIONS,
    POSTGRES_DEADLOCKS,
    POSTGRES_HIT_RATE,
    POSTGRES_OLDEST_TRANSACTION,
    POSTGRES_ROUND_TRIP,
    POSTGRES_SIZE,
    POSTGRES_TRANSACTIONS,
    QUEUE_LENGTH,
    TASKS_ENDED,
    VALKEY_COMMANDS,
    VALKEY_HIT_RATE,
    VALKEY_KEYS_REMOVED,
    VALKEY_MEMORY,
    VALKEY_ROUND_TRIP,
    WORKER_BUSY,
    WORKER_HEARTBEAT_AGE,
)
from apps.operations.dashboard import (
    Fact,
    Finding,
    HistoryChart,
    Kept,
    Runbook,
    Section,
    Tab,
    Unavailable,
    Value,
    View,
    ago,
    kept_check,
    time_text,
)
from apps.operations.registry import ALL_STAFF, SUPERUSERS
from apps.operations.releases import running_release, short
from apps.operations.thresholds import (
    HEARTBEAT_LATE_AFTER,
    QUEUE_PROBLEM,
    QUEUE_WARNING,
    TRANSACTION_WARNING,
    email_delay,
    status_check_delay,
)
from apps.ratings.freshness import RatingFreshness, rating_freshness
from apps.webhooks.status import webhook_status
from config import operations
from config.data_stores import PostgresSessions, ValkeyInfo
from config.operations import WorkerHeartbeat
from config.scheduled_jobs import JobState

# The permission behind each count (OD26): the one that guards the admin
# list its records are in.
VIEW_MATCHES: Final = "matches.view_match"
VIEW_QUESTIONS: Final = "clubs.view_organizerverificationrequest"
VIEW_REREVIEWS: Final = "clubs.view_organizerrereview"
VIEW_APP_REVIEWS: Final = "partners.view_applicationreview"
VIEW_ACCOUNTS: Final = "accounts.view_user"


# Text


def _known[T](read: Callable[[], T]) -> T | Unavailable:
    """What ``read`` returns, or that it failed, for a judge to go on.

    A judge that uses two reads must not let one that failed hide what
    the other one proves.
    """
    try:
        return read()
    except Unavailable as failed:
        return failed


def _number(name: str, count: Callable[[], int]) -> Callable[[View], int]:
    """A count that a fact and a judge share."""
    return lambda view: view.need(name, count)


# Tasks


def _heartbeat_text(view: View) -> str:
    beat = view.heartbeat
    if beat is None:
        return "none yet"
    return time_text(beat.at, view, none="") + (" late" if beat.late else "")


def _queues(view: View) -> dict[str, Any]:
    """Each queue: the tasks waiting now, and whether a worker reads it."""
    sizes = view.check(
        "broker_queue_sizes", operations.broker_queue_sizes, database=False
    )
    workers = task_health.worker_queues(view)
    return {
        "rows": [
            {
                "name": name,
                "waiting": None if sizes.value is None else sizes.value.get(name, 0),
                "worker": _worker_text(name, workers),
            }
            for name in operations._queue_names()
        ],
        "workers": workers,
    }


def _worker_text(name: str, workers: Kept[tuple[tuple[str, ...], ...]]) -> str:
    if not workers.ok:
        return "unavailable"
    if workers.value is None:
        return "not checked"
    return "yes" if any(name in queues for queues in workers.value) else "no worker"


def _waiting_now(view: View) -> dict[str, float]:
    """The tasks waiting in each queue, from the latest samples."""
    return {
        queue: value
        for (metric, queue), (_, value) in view.latest_samples.items()
        if metric == QUEUE_LENGTH.name
    }


def _judge_tasks(view: View) -> Finding:
    """The most serious thing that is known, even when a read failed."""
    beat = _known(lambda: view.heartbeat)
    waiting = _known(lambda: _waiting_now(view))
    jobs = _known(lambda: task_health.job_statuses(view))
    known_jobs = [] if isinstance(jobs, Unavailable) else jobs
    sizes = {} if isinstance(waiting, Unavailable) else waiting
    if isinstance(beat, WorkerHeartbeat) and beat.late:
        return Finding(
            Status.PROBLEM,
            f"The last worker heartbeat was {ago(beat.at, view)}.",
            Runbook.COMMON_CAUSES,
        )
    if long := [name for name, value in sizes.items() if value >= QUEUE_PROBLEM]:
        return _long_queues(Status.PROBLEM, long, sizes)
    if overdue := [job.name for job in known_jobs if job.overdue]:
        return Finding(
            Status.PROBLEM,
            f"Late or failing scheduled tasks: {_some(overdue)}.",
            Runbook.SCHEDULED_JOB,
        )
    if beat is None:
        return Finding(
            Status.WARNING, "No worker heartbeat yet.", Runbook.OPERATIONS_PAGE
        )
    if long := [name for name, value in sizes.items() if value >= QUEUE_WARNING]:
        return _long_queues(Status.WARNING, long, sizes)
    # Not late yet: the next run may succeed.
    if failed := [job.name for job in known_jobs if job.state is JobState.FAILING]:
        return Finding(
            Status.WARNING,
            f"The last run failed: {_some(failed)}.",
            Runbook.SCHEDULED_JOB,
        )
    if isinstance(beat, Unavailable) or Unavailable in (type(waiting), type(jobs)):
        raise Unavailable
    return Finding(Status.OK, f"The last worker heartbeat was {ago(beat.at, view)}.")


def _some(names: list[str], shown: int = 3) -> str:
    """The first names, and how many more there are."""
    text = ", ".join(names[:shown])
    more = len(names) - shown
    return f"{text}, and {more} more" if more > 0 else text


def _long_queues(
    status: Status, names: list[str], waiting: dict[str, float]
) -> Finding:
    text = ", ".join(f"{name} ({waiting[name]:,.0f})" for name in names)
    return Finding(status, f"Many tasks waiting: {text}.", Runbook.COMMON_CAUSES)


# Data stores


def _valkey_text(view: View) -> str:
    return "Answering" if view.cache_answers else "Cannot be reached"


def _judge_data_stores(view: View) -> Finding:
    """The most serious thing that is known, even when a read failed."""
    size = _known(lambda: data_stores.size(view))
    sessions = _known(lambda: data_stores.sessions(view))
    # It fails without asking when the cache does not answer.
    valkey = _known(lambda: data_stores.valkey(view))
    disk = data_stores.judge_size(size) if isinstance(size, int) else []
    judged = list(disk)
    if isinstance(sessions, PostgresSessions):
        judged += data_stores.judge_sessions(sessions)
    if isinstance(valkey, ValkeyInfo):
        judged += data_stores.judge_valkey(valkey)
    if not view.cache_answers:
        problems = [one.text for one in judged if one.status is Status.PROBLEM]
        return Finding(
            Status.PROBLEM,
            " ".join(["Valkey cannot be reached.", *problems]),
            Runbook.COMMON_CAUSES,
        )
    for status in (Status.PROBLEM, Status.WARNING):
        if texts := [one.text for one in judged if one.status is status]:
            return Finding(status, " ".join(texts), Runbook.DATA_STORES)
    if Unavailable in (type(size), type(sessions), type(valkey)):
        raise Unavailable
    texts = ["Postgres and Valkey answer.", *(one.text for one in disk)]
    return Finding(Status.OK, " ".join(texts))


# Release


def _judge_release(view: View) -> Finding:
    """The most serious thing that is known, even when a read failed."""
    pending = _known(lambda: release_tab.unapplied(view))
    reported = _known(lambda: release_tab.reported(view))
    checked = _known(lambda: release_tab.last_status_check(view))
    running = running_release()
    if isinstance(pending, int) and pending:
        return Finding(
            Status.PROBLEM, f"Migrations not applied: {pending:,}.", Runbook.RELEASE
        )
    if running and isinstance(reported, release_tab.Reported):
        worker = reported.worker
        if worker != running:
            what = (
                "The worker has not reported its release yet"
                if worker is None
                else f"The web runs release {short(running)}, and the worker "
                f"{short(worker)}"
            )
            return Finding(
                Status.WARNING,
                f"{what}. A worker reports within about 5 minutes of a deploy.",
                Runbook.RELEASE,
            )
    if settings.STATUS_CHECKS_ALERT_ENABLED and checked is None:
        # The cache keeps the time for 2 hours after the task's last run.
        return Finding(
            Status.WARNING,
            "OPEN knows of no recent successful status page check.",
            Runbook.STATUS_CHECKS,
        )
    if isinstance(checked, datetime) and view.now - checked > status_check_delay():
        return Finding(
            Status.WARNING,
            f"The last successful status page check was {ago(checked, view)}.",
            Runbook.STATUS_CHECKS,
        )
    if Unavailable in (type(pending), type(reported), type(checked)):
        raise Unavailable
    if running:
        return Finding(
            Status.OK, f"The web and the worker run release {short(running)}."
        )
    if settings.SENTRY_RELEASE:
        return Finding(
            Status.OK, "The release that is set is neither a commit nor a version."
        )
    return Finding(Status.OK, "No release is set.")


# Delivery


def _outbox(view: View) -> operations.EmailOutbox:
    return view.need("email_outbox", operations.email_outbox)


def _emails_on_time(view: View) -> bool:
    return view.need("email_status", email_status) == "ok"


def _webhooks_on_time(view: View) -> bool:
    return view.need("webhook_status", webhook_status) == "ok"


def _on_time_text(on_time: bool) -> str:
    return "On time" if on_time else "Delayed"


def _judge_delivery(view: View) -> Finding:
    """One that is late shows even when the other cannot be read."""
    emails = _known(lambda: _emails_on_time(view))
    webhooks = _known(lambda: _webhooks_on_time(view))
    if emails is False and webhooks is False:
        # Both at once: most likely the worker.
        return Finding(
            Status.PROBLEM,
            "Emails and webhook events are late.",
            Runbook.COMMON_CAUSES,
        )
    if emails is False:
        return Finding(Status.PROBLEM, "Emails are late.", Runbook.EMAILS_LATE)
    if webhooks is False:
        return Finding(
            Status.PROBLEM, "Webhook events are late.", Runbook.WEBHOOKS_LATE
        )
    if isinstance(emails, Unavailable) or isinstance(webhooks, Unavailable):
        raise Unavailable
    return Finding(Status.OK, "Emails and webhook events are on time.")


# Ratings


def _latest_change_text(view: View) -> str:
    at = view.need("latest_rating_change", operations._latest_rating_change)
    return time_text(at, view, none="No ratings yet")


def _oldest_unrated_text(view: View) -> str:
    """Kept, because it loads the engine snapshot (OD19)."""
    kept = kept_check(view, "oldest_unrated_match", operations._oldest_unrated_match)
    if not kept.ok:
        raise Unavailable
    if kept.checked_at is None:
        return "Load the page again to check"
    text = time_text(kept.value, view, none="none")
    return f"{text}, checked {kept.checked_at:%H:%M} UTC"


def _provisional_text(view: View) -> str:
    rows = view.need("provisional_ratings", operations._provisional_ratings)
    return ", ".join(f"{row.label} {row.count:,}" for row in rows) or "none"


def _replays(view: View) -> dict[str, Any]:
    return {"replays": view.need("recent_replays", operations._recent_replays)}


def _judge_ratings(view: View) -> Finding:
    freshness: RatingFreshness = view.need("rating_freshness", rating_freshness)
    if freshness.status == "ok":
        return Finding(Status.OK, "Ratings are up to date.")
    waited = timedelta(seconds=freshness.oldest_pending_age_seconds or 0)
    return Finding(
        Status.PROBLEM,
        f"The oldest change not in the ratings has waited "
        f"{timesince(view.now - waited, view.now)}.",
        Runbook.RATINGS_LATE,
    )


# Matches

_disputed_or_held = _number(
    "disputed_or_held", lambda: operations._disputed_or_held_count()
)


def _disputed_or_held_text(view: View) -> Value:
    changelist = reverse("admin:matches_match_changelist")
    return Value(
        f"{_disputed_or_held(view):,}", href=f"{changelist}?held=yes", link="Review"
    )


def _judge_matches(view: View) -> Finding:
    # Never a problem: moderators do not review single matches (ADR 0034).
    return Finding(Status.OK, f"{_disputed_or_held(view):,} disputed or held.")


# Activity

_open_questions = _number("open_questions", lambda: operations._open_question_count())
_overdue_questions = _number(
    "overdue_questions", lambda: operations._overdue_question_count()
)
_open_rereviews = _number("open_rereviews", lambda: operations._open_rereview_count())
_open_app_reviews = _number(
    "open_app_reviews", lambda: operations._open_app_review_count()
)

# Each queue that adds to the number waiting. The overdue questions are
# some of the open ones.
_REVIEW_QUEUES: Final = (
    (VIEW_QUESTIONS, _open_questions),
    (VIEW_REREVIEWS, _open_rereviews),
    (VIEW_APP_REVIEWS, _open_app_reviews),
)


def _judge_activity(view: View) -> Finding:
    """Only from the counts this person may see."""
    if view.may_see(VIEW_QUESTIONS) and (overdue := _overdue_questions(view)):
        return Finding(
            Status.WARNING,
            f"Overdue moderator questions: {overdue:,}.",
            Runbook.OPERATIONS_PAGE,
        )
    waiting = sum(
        count(view) for seen_by, count in _REVIEW_QUEUES if view.may_see(seen_by)
    )
    return Finding(Status.OK, f"Waiting for review: {waiting:,}.")


def _count_fact(title: str, seen_by: str, count: Callable[[View], int]) -> Fact:
    return Fact(title, seen_by, lambda view: f"{count(view):,}")


TABS: Final = (
    Tab(
        slug="requests",
        title="Requests",
        judge=request_health.judge,
        facts=(
            Fact("Server errors", ALL_STAFF, request_health.server_errors_text),
            Fact("How busy the web is", ALL_STAFF, request_health.busy_text),
            Fact("Most requests at once", ALL_STAFF, request_health.at_once_text),
        ),
        facts_title="In about the past 15 minutes",
        note="The number of requests, the error rate, the response times by "
        "area, and the 429 answers leave out the sign-in area, because the "
        "number of sign-ins is not for all staff. p50 and p95 are estimates from "
        "counts in ranges. Health checks are not counted, and static files are part of Other.",
        sections=(
            Section(
                "Failing and slow operations",
                ALL_STAFF,
                "admin/operations/failing_operations.html",
                request_health.operations,
            ),
            Section(
                "Refused partner requests",
                ALL_STAFF,
                "admin/operations/partner_errors.html",
                request_health.partner_errors,
            ),
        ),
        charts=request_health.CHARTS,
    ),
    Tab(
        slug="tasks",
        title="Tasks",
        judge=_judge_tasks,
        facts=(Fact("Last worker heartbeat", ALL_STAFF, _heartbeat_text),),
        sections=(
            Section(
                "Scheduled tasks",
                ALL_STAFF,
                "admin/operations/scheduled_tasks.html",
                task_health.scheduled_tasks,
            ),
            Section(
                "Workers",
                ALL_STAFF,
                "admin/operations/workers.html",
                task_health.workers,
            ),
            Section("Queues", ALL_STAFF, "admin/operations/queues.html", _queues),
            Section(
                "Running now",
                ALL_STAFF,
                "admin/operations/running_now.html",
                task_health.running_now,
            ),
            Section(
                "Task runs",
                ALL_STAFF,
                "admin/operations/task_runs.html",
                task_health.task_runs,
            ),
            Section(
                "Failures by task and day",
                ALL_STAFF,
                "admin/operations/task_failures.html",
                task_health.failures_by_day,
            ),
        ),
        charts=(
            HistoryChart(
                "queue-length",
                "Tasks waiting",
                QUEUE_LENGTH.name,
                "Tasks",
                on_overview=True,
            ),
            HistoryChart(
                "tasks-ended",
                "Task runs by how they ended",
                TASKS_ENDED.name,
                "Runs",
                kind=ChartKind.STACKED_BARS,
            ),
            HistoryChart(
                "worker-busy",
                "How busy the worker is",
                WORKER_BUSY.name,
                "Time in use",
                series_label="Worker",
            ),
            # Also on the Delivery tab, which has its own page.
            HistoryChart(
                "tasks-oldest-email-age",
                "Age of the oldest waiting email",
                OLDEST_EMAIL_AGE.name,
                "Age",
                series_label="Oldest email",
                threshold=lambda: Threshold(email_delay().total_seconds(), "Late"),
            ),
            HistoryChart(
                "worker-heartbeat-age",
                "Time since the last worker heartbeat",
                WORKER_HEARTBEAT_AGE.name,
                "Time",
                series_label="Heartbeat",
                threshold=lambda: Threshold(
                    HEARTBEAT_LATE_AFTER.total_seconds(), "Late"
                ),
            ),
        ),
    ),
    Tab(
        slug="data-stores",
        title="Data stores",
        judge=_judge_data_stores,
        facts=(
            Fact(
                "Postgres",
                ALL_STAFF,
                lambda view: "Answering: this page is read from it",
            ),
            Fact("Valkey", ALL_STAFF, _valkey_text),
        ),
        sections=(
            Section("Disk", ALL_STAFF, "admin/operations/disk.html", data_stores.disk),
            Section(
                "Postgres now",
                ALL_STAFF,
                "admin/operations/named_values.html",
                data_stores.postgres_now,
            ),
            Section(
                "Largest tables and indexes",
                ALL_STAFF,
                "admin/operations/largest_tables.html",
                data_stores.largest,
            ),
            Section(
                "Last cleanup of each table",
                VIEW_ACCOUNTS,
                "admin/operations/named_values.html",
                data_stores.last_cleanups,
            ),
            Section(
                "Valkey now",
                ALL_STAFF,
                "admin/operations/valkey_now.html",
                data_stores.valkey_now,
            ),
        ),
        charts=(
            HistoryChart(
                "postgres-size",
                "Size of the database",
                POSTGRES_SIZE.name,
                "Size",
                series_label="Database",
            ),
            HistoryChart(
                "postgres-connections",
                "Connections to Postgres",
                POSTGRES_CONNECTIONS.name,
                "Connections",
            ),
            HistoryChart(
                "postgres-transactions",
                "Transactions of Postgres",
                POSTGRES_TRANSACTIONS.name,
                "Transactions",
                kind=ChartKind.STACKED_BARS,
            ),
            HistoryChart(
                "postgres-deadlocks",
                "Deadlocks",
                POSTGRES_DEADLOCKS.name,
                "Deadlocks",
                series_label="Deadlocks",
            ),
            HistoryChart(
                "postgres-oldest-transaction",
                "Longest open transaction",
                POSTGRES_OLDEST_TRANSACTION.name,
                "Time",
                series_label="Longest",
                threshold=lambda: Threshold(
                    TRANSACTION_WARNING.total_seconds(), "Too long"
                ),
            ),
            HistoryChart(
                "postgres-hit-rate",
                "Reads that Postgres had in memory",
                POSTGRES_HIT_RATE.name,
                "Share of reads",
                series_label="Postgres",
            ),
            HistoryChart(
                "postgres-round-trip",
                "Round trip to Postgres",
                POSTGRES_ROUND_TRIP.name,
                "Time",
                series_label="Postgres",
            ),
            HistoryChart(
                "valkey-memory", "Memory of Valkey", VALKEY_MEMORY.name, "Memory"
            ),
            HistoryChart(
                "valkey-commands",
                "Commands to Valkey a second",
                VALKEY_COMMANDS.name,
                "Commands a second",
                series_label="Commands",
            ),
            HistoryChart(
                "valkey-hit-rate",
                "Reads that Valkey had the key for",
                VALKEY_HIT_RATE.name,
                "Share of reads",
                series_label="Valkey",
            ),
            HistoryChart(
                "valkey-keys-removed",
                "Keys that Valkey removed",
                VALKEY_KEYS_REMOVED.name,
                "Keys",
                kind=ChartKind.STACKED_BARS,
            ),
            HistoryChart(
                "valkey-round-trip",
                "Round trip to Valkey",
                VALKEY_ROUND_TRIP.name,
                "Time",
                series_label="Valkey",
            ),
        ),
    ),
    Tab(
        slug="release",
        title="Release",
        judge=_judge_release,
        facts=(
            Fact("Migrations not applied", ALL_STAFF, release_tab.unapplied_text),
            Fact(
                "Last successful status page check",
                ALL_STAFF,
                release_tab.status_check_text,
            ),
        ),
        sections=(
            Section(
                "Running release",
                ALL_STAFF,
                "admin/operations/running_release.html",
                release_tab.running,
            ),
            Section(
                "Versions",
                ALL_STAFF,
                "admin/operations/named_values.html",
                release_tab.versions,
            ),
            Section(
                "Feature switches",
                ALL_STAFF,
                "admin/operations/named_values.html",
                release_tab.switches,
            ),
            Section(
                "Optional services",
                ALL_STAFF,
                "admin/operations/named_values.html",
                release_tab.services,
            ),
        ),
    ),
    Tab(
        slug="delivery",
        title="Delivery",
        judge=_judge_delivery,
        facts=(
            Fact(
                "Emails waiting", ALL_STAFF, lambda view: f"{_outbox(view).waiting:,}"
            ),
            Fact(
                "Oldest email",
                ALL_STAFF,
                lambda view: time_text(_outbox(view).oldest, view, none="none"),
            ),
            Fact(
                "Emails", ALL_STAFF, lambda view: _on_time_text(_emails_on_time(view))
            ),
            Fact(
                "Webhook events",
                ALL_STAFF,
                lambda view: _on_time_text(_webhooks_on_time(view)),
            ),
        ),
        charts=(
            HistoryChart(
                "emails-waiting",
                "Emails waiting",
                EMAILS_WAITING.name,
                "Emails",
                series_label="Emails",
            ),
            HistoryChart(
                "oldest-email-age",
                "Age of the oldest waiting email",
                OLDEST_EMAIL_AGE.name,
                "Age",
                series_label="Oldest email",
                threshold=lambda: Threshold(email_delay().total_seconds(), "Late"),
            ),
        ),
    ),
    Tab(
        slug="services",
        title="Services",
        judge=service_health.judge,
        note="OPEN counts the calls that it makes anyway. It never calls a "
        "service to test it. The charts get each hour after it ends.",
        sections=(
            Section(
                "Services now",
                ALL_STAFF,
                "admin/operations/services.html",
                service_health.services_now,
            ),
        ),
        charts=service_health.CHARTS,
    ),
    Tab(
        slug="security",
        title="Security",
        judge=security_tab.judge,
        note="Counts of what OPEN refused, never who caused it. The charts get "
        "each hour after it ends. The usual range is what that hour of the day "
        "held on 8 of 10 days in the past 4 weeks. Only 24 hours and 7 days show "
        "it, because the longer ranges add several hours together.",
        facts=security_tab.FACTS,
        sections=(
            Section(
                "Refusals by reason",
                SUPERUSERS,
                "admin/operations/security_reasons.html",
                security_tab.reasons,
            ),
        ),
        charts=security_tab.CHARTS,
    ),
    Tab(
        slug="ratings",
        title="Ratings",
        note="These are demonstration ratings.",
        judge=_judge_ratings,
        facts=(
            Fact("Latest rating change", ALL_STAFF, _latest_change_text),
            Fact("Oldest unrated match", ALL_STAFF, _oldest_unrated_text),
            Fact("Provisional ratings", ALL_STAFF, _provisional_text),
        ),
        sections=(
            Section("Replays", ALL_STAFF, "admin/operations/replays.html", _replays),
        ),
    ),
    Tab(
        slug="matches",
        title="Matches",
        judge=_judge_matches,
        facts=(Fact("Disputed or held matches", VIEW_MATCHES, _disputed_or_held_text),),
    ),
    Tab(
        slug="activity",
        title="Activity",
        judge=_judge_activity,
        facts_title="Review queues",
        facts=(
            _count_fact("Open moderator questions", VIEW_QUESTIONS, _open_questions),
            _count_fact(
                "Overdue moderator questions", VIEW_QUESTIONS, _overdue_questions
            ),
            _count_fact("Open re-reviews", VIEW_REREVIEWS, _open_rereviews),
            _count_fact("Open app reviews", VIEW_APP_REVIEWS, _open_app_reviews),
        ),
    ),
)
