"""What the Activity tab shows (#814, ADR 0165: OD7, OD8, OD26).

- each review queue, from the stored samples of ``review_queues``;
- how many Audit Events there were, by group and by action, on days that have
  ended;
- the system's own events: releases, engine versions, replays, bulk voids, and
  webhook endpoints that OPEN turned off.

The admin lists of reports leave out those about the viewer. So a number of such a
queue would tell them of one, and it is hidden from everybody who may have one.

No queue is counted while someone looks, because the time of a report could
tell who sent it. Nothing here names a person or a record (OD3).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final

from django.db.models import Count, F, Max, Window
from django.db.models.functions import Lag, TruncDate
from django.urls import reverse
from django.utils.timesince import timesince

from apps.audit.models import AuditAction
from apps.charts.components import (
    CategoryHeatmap,
    ChartKind,
    ChartSeries,
    Status,
    Timeline,
    TimelineEvent,
)
from apps.operations import services
from apps.operations.audit_groups import GROUP_TITLES, LEFT_OUT, AuditGroup
from apps.operations.collectors import (
    AUDIT_ACTIONS,
    AUDIT_EVENTS,
    QUESTIONS_OVERDUE,
    QUEUE_CLOSE_TIME,
    QUEUE_CLOSED,
    QUEUE_OLDEST,
    QUEUE_WAITING,
    VIEW_AUDIT_EVENTS,
)
from apps.operations.dashboard import (
    Drawn,
    Fact,
    Finding,
    HistoryChart,
    Runbook,
    Section,
    Value,
    View,
)
from apps.operations.registry import ALL_STAFF, Metric, Unit
from apps.operations.releases import release_markers
from apps.operations.review_queues import (
    MODERATOR_QUESTIONS,
    QUEUES,
    OwnTie,
    QueueChart,
    ReviewQueue,
    own_ties,
)
from apps.operations.services import Point, Series, TimeRange
from apps.operations.thresholds import (
    LEAST_CLOSED,
    QUEUE_CLOSED_KNOWN_FOR,
    QUEUE_WAITING_KNOWN_FOR,
)
from apps.ratings.models import RatingReplay

_DAY: Final = timedelta(days=1)

NOTE: Final = (
    "What waits in a review queue is counted each hour, what was closed once a day, "
    "and Audit Events after each day ends."
)

# The review queues

_UNAVAILABLE: Final = "unavailable"


@dataclass(frozen=True, slots=True)
class _Queue:
    """The newest stored numbers of one queue. None is not known."""

    waiting: float | None
    oldest: float | None
    closed: float | None
    # The median in seconds. None too when so few were closed that none is
    # stored.
    close_time: float | None


def _hidden(queue: ReviewQueue, view: View) -> bool:
    """Whether the queue may hold a report about the viewer. Also when that
    cannot be read. It never raises, because each page asks it for its links."""
    if queue.hidden_by is None:
        return False
    ties = _own_ties(view)
    return ties is None or queue.hidden_by in ties


def _own_ties(view: View) -> frozenset[OwnTie] | None:
    check = view.check("own_ties", lambda: own_ties(view.user))
    return check.value if check.ok else None


def _shown_queues(view: View) -> list[ReviewQueue]:
    """The queues of which this person may know the numbers."""
    return [
        queue
        for queue in QUEUES
        if view.may_see(queue.seen_by) and not _hidden(queue, view)
    ]


def _hourly(view: View) -> dict[tuple[str, str], tuple[datetime, float]]:
    """The recent hourly samples of the queues this person may see."""
    shown = _shown_queues(view)
    names = [by[q.slug].name for by in (QUEUE_WAITING, QUEUE_OLDEST) for q in shown]
    if MODERATOR_QUESTIONS in shown:
        names.append(QUESTIONS_OVERDUE.name)
    since = view.now - QUEUE_WAITING_KNOWN_FOR
    return view.need("queue_samples", lambda: services.read_latest(names, since))


def _daily(view: View) -> dict[tuple[str, str], tuple[date, float]]:
    shown = _shown_queues(view)
    names = [by[q.slug].name for by in (QUEUE_CLOSED, QUEUE_CLOSE_TIME) for q in shown]
    since = (view.now.astimezone(UTC) - QUEUE_CLOSED_KNOWN_FOR).date()
    return view.need("queue_days", lambda: services.read_latest_days(names, since))


def _now(metric: Metric, view: View) -> float | None:
    found = _hourly(view).get((metric.name, ""))
    return None if found is None else found[1]


def _read_queue(queue: ReviewQueue, view: View) -> _Queue:
    days = _daily(view)
    _, closed = days.get((QUEUE_CLOSED[queue.slug].name, ""), (None, None))
    # One collector stores both. A median from before too few were closed may be
    # here still, and ``_closed_text`` does not show it.
    _, median = days.get((QUEUE_CLOSE_TIME[queue.slug].name, ""), (None, None))
    return _Queue(
        waiting=_now(QUEUE_WAITING[queue.slug], view),
        oldest=_now(QUEUE_OLDEST[queue.slug], view),
        closed=closed,
        close_time=median,
    )


def _length(seconds: float, view: View) -> str:
    if seconds < 60:
        return "less than a minute"
    return timesince(view.now - timedelta(seconds=seconds), view.now, depth=1)


def _waiting_text(queue: _Queue, view: View) -> str:
    if queue.waiting is None or queue.oldest is None:
        return "How many wait is unavailable"
    if not queue.waiting:
        return "None waiting"
    return f"{queue.waiting:,.0f} waiting, the oldest for {_length(queue.oldest, view)}"


def _closed_text(queue: _Queue, view: View) -> str:
    if queue.closed is None:
        return "How many were closed is unavailable"
    if not queue.closed:
        return "None closed in the past 30 days"
    text = f"Closed in the past 30 days: {queue.closed:,.0f}, "
    if queue.closed < LEAST_CLOSED:
        return text + "too few for a median"
    if queue.close_time is None:
        return text + "median time to close unavailable"
    return text + f"median time to close {_length(queue.close_time, view)}"


def _review(queue: ReviewQueue, text: str) -> Value:
    return Value(text, href=f"{reverse(queue.changelist)}?open=yes", link="Review")


def _hidden_text(queue: ReviewQueue, view: View) -> str:
    if _own_ties(view) is None:
        return "Not shown, because OPEN could not check whether one may be about you"
    return f"Not shown, because {queue.hidden_by}"


def _queue_fact(queue: ReviewQueue) -> Fact:
    def read(view: View) -> Value:
        if _hidden(queue, view):
            return _review(queue, _hidden_text(queue, view))
        found = _read_queue(queue, view)
        if found.waiting is None and found.closed is None:
            return _review(queue, _UNAVAILABLE)
        texts = (_waiting_text(found, view), _closed_text(found, view))
        return _review(queue, ". ".join(texts))

    return Fact(queue.title, queue.seen_by, read)


def _overdue_text(view: View) -> Value:
    overdue = _now(QUESTIONS_OVERDUE, view)
    text = _UNAVAILABLE if overdue is None else f"{overdue:,.0f}"
    return _review(MODERATOR_QUESTIONS, text)


FACTS: Final = (
    *map(_queue_fact, QUEUES),
    Fact("Overdue Moderator Questions", MODERATOR_QUESTIONS.seen_by, _overdue_text),
)


def judge(view: View) -> Finding:
    """Only from the queues this person may see, and it never tells that
    another one could not be read (OD26).

    A Moderator Question waits for the Organizer, and its request is in the sum
    already. So questions only count when they are overdue.
    """
    queues = _shown_queues(view)
    if not queues:
        return Finding(Status.OK, "Nothing is checked here.")
    waiting = {queue: _now(QUEUE_WAITING[queue.slug], view) for queue in queues}
    if MODERATOR_QUESTIONS in waiting:
        overdue = _now(QUESTIONS_OVERDUE, view)
        if overdue:
            return Finding(
                Status.WARNING,
                f"Overdue Moderator Questions: {overdue:,.0f}.",
                Runbook.OPERATIONS_PAGE,
            )
        if overdue is None:
            waiting[MODERATOR_QUESTIONS] = None
    unknown = [queue.title for queue, count in waiting.items() if count is None]
    if unknown:
        return Finding(
            Status.UNAVAILABLE,
            "The review queues have no recent count."
            if len(unknown) == len(queues)
            else f"No recent count of: {', '.join(unknown)}.",
            Runbook.OPERATIONS_PAGE,
        )
    total = sum(
        count or 0
        for queue, count in waiting.items()
        if queue is not MODERATOR_QUESTIONS
    )
    return Finding(Status.OK, f"Waiting for review: {total:,.0f}.")


# The charts. Eight lines are too many for one, so what OPEN checks and what
# people report have one each. No title names a queue: some may be hidden.

_QUEUE_OF: Final[Mapping[str, ReviewQueue]] = {
    by_slug[queue.slug].name: queue
    for queue in QUEUES
    for by_slug in (QUEUE_WAITING, QUEUE_OLDEST)
}


def _queue_chart(
    chart_id: str,
    title: str,
    y_label: str,
    metrics: Mapping[str, Metric],
    lines: QueueChart,
) -> HistoryChart:
    first, *others = (queue for queue in QUEUES if queue.chart is lines)
    return HistoryChart(
        chart_id,
        title,
        metrics[first.slug].name,
        y_label,
        series_label=first.title,
        also=tuple((metrics[queue.slug].name, queue.title) for queue in others),
        hides=lambda metric, view: _hidden(_QUEUE_OF[metric], view),
    )


# Two groups share a color of the chart, which has six.
_TOGETHER: Final = (AuditGroup.PARTNER_APPS, AuditGroup.WEBHOOKS)


def _group_lines(found: Sequence[Series]) -> list[ChartSeries]:
    """A part for each group, with the two of ``_TOGETHER`` as one."""
    points = {series.label: series.points for series in found}
    lines = []
    for group, title in GROUP_TITLES.items():
        if group == _TOGETHER[0]:
            pairs = zip(*(points[one] for one in _TOGETHER), strict=True)
            joined = [
                Point(
                    a.at,
                    None if a.value is None or b.value is None else a.value + b.value,
                    a.incomplete or b.incomplete,
                )
                for a, b in pairs
            ]
            lines.append(ChartSeries("Partner apps and webhooks", joined))
        elif group not in _TOGETHER:
            lines.append(ChartSeries(title, points[group]))
    return lines


CHARTS: Final = (
    _queue_chart(
        "reviews-waiting", "Reviews waiting", "Items", QUEUE_WAITING, QueueChart.REVIEWS
    ),
    _queue_chart(
        "reviews-oldest",
        "Age of the oldest review",
        "Age",
        QUEUE_OLDEST,
        QueueChart.REVIEWS,
    ),
    _queue_chart(
        "reports-waiting", "Reports waiting", "Items", QUEUE_WAITING, QueueChart.REPORTS
    ),
    _queue_chart(
        "reports-oldest",
        "Age of the oldest report",
        "Age",
        QUEUE_OLDEST,
        QueueChart.REPORTS,
    ),
    HistoryChart(
        "audit-events",
        "Audit Events by group",
        AUDIT_EVENTS.name,
        "Events",
        kind=ChartKind.STACKED_BARS,
        drawn=Drawn(Unit.COUNT, _group_lines),
    ),
)


# Audit Events


def _days_of(time_range: TimeRange) -> int:
    return time_range.length // _DAY


def _by_day(view: View) -> dict[str, Any]:
    """Always 30 days, whatever the range: a day is a column."""
    found = view.need(
        "audit_days",
        lambda: services.read_series([AUDIT_EVENTS.name], TimeRange.MONTH),
    )
    lines = [
        ChartSeries(GROUP_TITLES[AuditGroup(series.label)], series.points)
        for series in found[AUDIT_EVENTS.name]
    ]
    return {
        "chart": CategoryHeatmap(
            "audit-events-by-day", "Events on each day", Unit.COUNT, "Group", lines
        )
    }


def _change_text(change: float) -> str:
    return f"{change:+,.0f}" if change else "No change"


def _by_action(view: View) -> dict[str, Any]:
    """The actions, most frequent first, and how that changed.

    Rows are kept for 13 months, so that range has no period before it.
    """
    compared = view.time_range is not TimeRange.YEAR
    days = _days_of(view.time_range)

    def read(periods_back: int) -> dict[str, float]:
        totals = services.read_totals(
            [AUDIT_ACTIONS.name], view.time_range, periods_back=periods_back
        )
        return {label: count for (_, label), count in totals.items()}

    counts = view.need("audit_actions", lambda: read(0))
    before = view.need("audit_actions_before", lambda: read(1)) if compared else {}
    rows = sorted(
        (
            (-counts.get(action, 0), -before.get(action, 0), _action_name(action))
            for action in counts.keys() | before.keys()
        ),
    )
    shown = services.shown_days(2 * days if compared else days, view.now)
    counted = view.need(
        "audit_days_counted",
        lambda: {day for _, day in services.read_days(AUDIT_EVENTS.name, len(shown))},
    )
    return {
        "rows": [
            (
                name,
                f"{-count:,.0f}",
                f"{-earlier:,.0f}" if compared else "",
                _change_text(earlier - count) if compared else "",
            )
            for count, earlier, name in rows
            if count or earlier
        ],
        "compared": compared,
        "period": _period(shown[-days:]),
        # Such a day adds nothing, so its number would look too low.
        "missing": len(set(shown) - counted),
        "left_out": [_action_name(action) for action in LEFT_OUT],
    }


def _action_name(action: str) -> str:
    return str(AuditAction(action).label)


def _period(days: Sequence[date]) -> str:
    first, last = days[0], days[-1]
    return str(first) if first == last else f"{first} to {last}"


# System events

# The most that one page shows.
EVENTS_SHOWN: Final = 100
# The two actions that the system events tell of, with their text.
_SYSTEM_ACTIONS: Final[Mapping[str, tuple[str, str]]] = {
    AuditAction.MATCH_BULK_VOID: ("Matches", "Bulk voids"),
    AuditAction.WEBHOOK_DISABLE: ("Webhooks", "Webhook endpoints turned off by OPEN"),
}


def _releases(since: datetime) -> list[TimelineEvent]:
    return [
        TimelineEvent(marker.at, marker.label, "Deploy")
        for marker in release_markers(since)
    ]


def _replays(since: datetime) -> list[TimelineEvent]:
    """One event for each UTC day, at the time of its last replay."""
    days = (
        RatingReplay.objects.order_by()
        .filter(created_at__gte=since)
        .values(day=TruncDate("created_at", tzinfo=UTC))
        .annotate(count=Count("*"), last=Max("created_at"))
    )
    return [
        TimelineEvent(day["last"], f"Replays: {day['count']:,}", "Ratings")
        for day in days
    ]


def _engine_changes(since: datetime) -> list[TimelineEvent]:
    """The first replay with each other engine version than the one before."""
    replays = RatingReplay.objects.order_by("created_at", "id").annotate(
        before=Window(Lag("engine_version"), order_by=["created_at", "id"])
    )
    # The time is compared here. In the query it would hide the last replay from
    # before the range, which the first one in it is compared with.
    return [
        TimelineEvent(at, f"Engine {version}, before {before}", "Ratings")
        for at, version, before in replays.exclude(before=None)
        .exclude(before=F("engine_version"))
        .values_list("created_at", "engine_version", "before")
        if at >= since
    ]


def _audited(first: date, last: date) -> tuple[list[TimelineEvent], date | None]:
    """A day and a count, never a time (OD8), and the last day that is counted.
    After midnight that is not yet yesterday."""
    days = (last - first).days + 1
    if days < 1:
        return [], None
    found = services.read_days(AUDIT_ACTIONS.name, days, labels=_SYSTEM_ACTIONS)
    # The groups have a row for each counted day, also with nothing in it.
    counted = [day for _, day in services.read_days(AUDIT_EVENTS.name, days)]
    events = [
        TimelineEvent(
            _start_of(day),
            f"{_SYSTEM_ACTIONS[action][1]}: {count:,.0f}",
            _SYSTEM_ACTIONS[action][0],
            whole_day=True,
        )
        for (action, day), count in found.items()
        if count
    ]
    return events, max(counted, default=None)


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def _system_events(view: View) -> dict[str, Any]:
    """Whole UTC days for every kind, because some have a day and no time."""
    first = (view.now - view.time_range.length).astimezone(UTC).date()
    since = _start_of(first)
    reads: dict[str, Callable[[], list[TimelineEvent]]] = {
        "deploys": lambda: _releases(since),
        "replays_by_day": lambda: _replays(since),
        "engine_changes": lambda: _engine_changes(since),
    }
    events = [event for name, read in reads.items() for event in view.need(name, read)]
    audited = view.may_see(VIEW_AUDIT_EVENTS)
    counted_to = None
    if audited:
        last = services.last_shown_day(view.now)
        more, counted_to = view.need(
            "audited_system_events", lambda: _audited(first, last)
        )
        events += more
    events.sort(key=lambda event: event.at, reverse=True)
    return {
        "chart": Timeline("system-events", "Newest first", events[:EVENTS_SHOWN]),
        "more_than": EVENTS_SHOWN if len(events) > EVENTS_SHOWN else None,
        "first": str(first),
        # Releases are kept for exactly this long, so part of that day is gone.
        "first_is_cut": view.time_range is TimeRange.YEAR,
        "audited": audited,
        "counted_to": None if counted_to is None else str(counted_to),
    }


SECTIONS: Final = (
    Section(
        "System events",
        ALL_STAFF,
        "admin/operations/system_events.html",
        _system_events,
        uses_range=True,
    ),
    Section(
        "Audit Events by group and day",
        VIEW_AUDIT_EVENTS,
        "admin/operations/audit_days.html",
        _by_day,
    ),
    Section(
        "Audit Events by action",
        VIEW_AUDIT_EVENTS,
        "admin/operations/audit_actions.html",
        _by_action,
        uses_range=True,
    ),
)
