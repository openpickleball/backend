"""What the Totals tab shows (#815, ADR 0165: OD6, OD7, OD8, OD26).

How many Accounts, Organizers, Clubs, Events, partner apps, and other records
there are, and how that changed. Totals only: nothing says who a record is
about, who came back, or who was active (OD3, OD4).

All of it comes from stored rows. Nothing is counted while someone looks.

Each total has the permission of its records. So what more people see, the note
and the titles of the shared charts, names none of them.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from apps.charts.components import ChartKind, ChartSeries, Point, value_text
from apps.operations import services
from apps.operations.collectors import (
    ACCOUNT_DELETIONS,
    ACCOUNTS_TOTAL,
    CLUBS_TOTAL,
    DATA_EXPORTS_WAITING,
    EVENTS_TOTAL,
    LINKED_APPS_TOTAL,
    NEW_ACCOUNTS,
    OLDEST_DATA_EXPORT_AGE,
    ORGANIZERS_TOTAL,
    PARTNER_APPS_TOTAL,
    PICTURES_TO_DELETE,
    PLAYERS_TOTAL,
    PROFILE_PICTURES_TOTAL,
    PROVISIONAL_RATINGS,
    SETTLED_RATINGS,
    TASK_COUNTS,
    TASK_FAILURES,
    TASK_SECONDS,
    TASK_SUCCESSES,
    TASK_UNFINISHED,
    TASKS_ENDED,
    TOTALS,
    VIEW_ACCOUNTS,
    WEBHOOK_ENDPOINTS_TOTAL,
)
from apps.operations.dashboard import (
    Drawn,
    Fact,
    HistoryChart,
    Section,
    Unavailable,
    View,
)
from apps.operations.registry import Cadence, Metric, Unit
from apps.operations.services import Series, TimeRange
from apps.operations.task_health import average_seconds
from apps.operations.thresholds import (
    DAILY_TOTAL_KNOWN_FOR,
    EXPORTS_WAITING_KNOWN_FOR,
    WEEKLY_TOTAL_KNOWN_FOR,
)

NOTE: Final = (
    "Weekly numbers are taken at the start of a week, which begins on Monday at "
    "00:00 UTC, so the shorter time ranges show few of them."
)

_DAY: Final = timedelta(days=1)

# Only in the facts that need ``players.view_player``, never in the note.
_KEPT_PLAYERS: Final = (
    ". Players whose Account was deleted but whose matches stay are counted too."
)

# The labels of the two metrics that are split, as the page names them.
ORGANIZER_STATES: Final[Mapping[str, str]] = {
    "verified": "Verified",
    "in_trial": "In trial",
    "unverified": "Unverified",
    "closed": "Closed",
}
APP_STATES: Final[Mapping[str, str]] = {
    "not_requested": "No open request",
    "requested": "Requested",
    "approved": "Approved",
    "suspended": "Suspended",
    "revoked": "Revoked",
}

RATED_FORMATS: Final[Mapping[str, str]] = {"singles": "Singles", "doubles": "Doubles"}

# The daily and weekly metrics that the tab reads, and who may see what it shows
# of each. The last three belong to the Ratings tab (#812), so nothing is stored
# twice. All staff may see the provisional ratings alone, but here they are part
# of a number that needs the permission of the settled ones.
VIEW_RATED: Final = SETTLED_RATINGS.seen_by
_READ: Final = (
    *((metric, metric.seen_by) for metric in TOTALS if metric.cadence.daily),
    (PLAYERS_TOTAL, PLAYERS_TOTAL.seen_by),
    (PROVISIONAL_RATINGS, VIEW_RATED),
    (SETTLED_RATINGS, VIEW_RATED),
)


# The latest totals


def _days(view: View) -> dict[tuple[str, str], tuple[date, float]]:
    """The newest row of each daily and weekly total this person may see."""
    names = [metric.name for metric, seen_by in _READ if view.may_see(seen_by)]
    since = _oldest_day(WEEKLY_TOTAL_KNOWN_FOR, view)
    return view.need("latest_totals", lambda: services.read_latest_days(names, since))


def _oldest_day(known_for: timedelta, view: View) -> date:
    return (view.now.astimezone(UTC) - known_for).date()


def _latest(metric: Metric, view: View) -> tuple[date, dict[str, float]]:
    """The newest number of each label and its day, or ``Unavailable`` when it
    is too old to tell (OD21)."""
    days = _days(view)
    found = {label: days.get((metric.name, label)) for label in metric.labels}
    known = {label: row for label, row in found.items() if row is not None}
    weekly = metric.cadence is Cadence.WEEK
    known_for = WEEKLY_TOTAL_KNOWN_FOR if weekly else DAILY_TOTAL_KNOWN_FOR
    # One run stores all labels of a metric.
    if len(known) < len(found) or len({day for day, _ in known.values()}) != 1:
        raise Unavailable
    day = known[metric.labels[0]][0]
    if day < _oldest_day(known_for, view):
        raise Unavailable
    return day, {label: value for label, (_, value) in known.items()}


def _total(title: str, metric: Metric, note: str = "") -> Fact:
    def read(view: View) -> str:
        day, values = _latest(metric, view)
        return f"{values['']:,.0f} on {day}{note}"

    return Fact(title, metric.seen_by, read)


def _in_the_week_before(title: str, metric: Metric, note: str = "") -> Fact:
    def read(view: View) -> str:
        day, values = _latest(metric, view)
        first, last = day - Cadence.WEEK.value, day - _DAY
        return f"{values['']:,.0f} from {first} to {last}{note}"

    return Fact(title, metric.seen_by, read)


def _split_text(
    day: date, values: Mapping[str, float], names: Mapping[str, str]
) -> str:
    parts = ", ".join(f"{name}: {values[label]:,.0f}" for label, name in names.items())
    return f"{parts[0]}{parts[1:].lower()} on {day}"


def _split(title: str, metric: Metric, names: Mapping[str, str]) -> Fact:
    def read(view: View) -> str:
        return _split_text(*_latest(metric, view), names)

    return Fact(title, metric.seen_by, read)


def _rated_text(view: View) -> str:
    """Each rating is provisional or settled, so together they are all."""
    day, provisional = _latest(PROVISIONAL_RATINGS, view)
    other_day, settled = _latest(SETTLED_RATINGS, view)
    if day != other_day:
        raise Unavailable
    values = {label: provisional[label] + settled[label] for label in RATED_FORMATS}
    return _split_text(day, values, RATED_FORMATS) + _KEPT_PLAYERS


def _exports_text(view: View) -> str:
    names = (DATA_EXPORTS_WAITING.name, OLDEST_DATA_EXPORT_AGE.name)
    since: datetime = view.now - EXPORTS_WAITING_KNOWN_FOR
    found = view.need("exports_waiting", lambda: services.read_latest(names, since))
    waiting, oldest = (found.get((name, "")) for name in names)
    if waiting is None or oldest is None:
        raise Unavailable
    if not waiting[1]:
        return "None"
    return f"{waiting[1]:,.0f}, the oldest for {value_text(Unit.SECONDS, oldest[1])}"


FACTS: Final = (
    _total("Accounts", ACCOUNTS_TOTAL),
    _total("Players", PLAYERS_TOTAL, _KEPT_PLAYERS),
    Fact("Rated players", VIEW_RATED, _rated_text),
    _in_the_week_before("New Accounts", NEW_ACCOUNTS),
    # The number also holds what OD7 left out before. Never say more than this.
    _in_the_week_before(
        "Account deletions",
        ACCOUNT_DELETIONS,
        ". Deletions also hold Accounts that a moderator removed.",
    ),
    _total("Profile pictures", PROFILE_PICTURES_TOTAL),
    _total("Pictures waiting to be deleted", PICTURES_TO_DELETE),
    _split("Organizers", ORGANIZERS_TOTAL, ORGANIZER_STATES),
    _total("Clubs", CLUBS_TOTAL),
    _total("Events", EVENTS_TOTAL),
    _split("Partner apps", PARTNER_APPS_TOTAL, APP_STATES),
    _total("Linked apps", LINKED_APPS_TOTAL),
    _total("Webhook endpoints", WEBHOOK_ENDPOINTS_TOTAL),
    Fact("Data exports waiting", VIEW_ACCOUNTS, _exports_text),
)


# The charts


def _named(names: Mapping[str, str]) -> Callable[[Sequence[Series]], list[ChartSeries]]:
    return lambda found: [ChartSeries(names[one.label], one.points) for one in found]


def _rated(found: Sequence[Series]) -> list[ChartSeries]:
    """The provisional and the settled ratings of each format as one line. A gap
    in either is a gap, never a part of the number (OD21). A series without a row
    for today ends yesterday, and then so does the sum."""
    lines = []
    for label, name in RATED_FORMATS.items():
        both = [one.points for one in found if one.label == label]
        lines.append(ChartSeries(name, tuple(map(_sum, zip(*both, strict=False)))))
    return lines


def _sum(points: Sequence[Point]) -> Point:
    values = [point.value for point in points if point.value is not None]
    return Point(
        points[0].at,
        sum(values) if len(values) == len(points) else None,
        any(point.incomplete for point in points),
    )


def _states(
    chart_id: str, metric: Metric, y_label: str, names: Mapping[str, str]
) -> HistoryChart:
    return HistoryChart(
        chart_id,
        metric.title,
        metric.name,
        y_label,
        kind=ChartKind.STACKED_BARS,
        drawn=Drawn(Unit.COUNT, _named(names)),
    )


CHARTS: Final = (
    # Each line has a permission of its own, so the title names none of them.
    HistoryChart(
        "weekly-totals",
        "Totals, counted each week",
        ACCOUNTS_TOTAL.name,
        "Total",
        series_label="Accounts",
        also=(
            (PLAYERS_TOTAL.name, "Players"),
            (LINKED_APPS_TOTAL.name, "Linked apps"),
            (PROFILE_PICTURES_TOTAL.name, "Profile pictures"),
            (PICTURES_TO_DELETE.name, "Pictures waiting to be deleted"),
        ),
    ),
    HistoryChart(
        "joined-and-left",
        "Accounts that joined and left in the week before",
        NEW_ACCOUNTS.name,
        "Accounts",
        series_label="New Accounts",
        also=((ACCOUNT_DELETIONS.name, "Deletions"),),
    ),
    HistoryChart(
        "rated-players",
        "Rated players",
        PROVISIONAL_RATINGS.name,
        "Players",
        also=((SETTLED_RATINGS.name, ""),),
        drawn=Drawn(Unit.COUNT, _rated, seen_by=VIEW_RATED),
    ),
    _states("organizers-by-state", ORGANIZERS_TOTAL, "Organizers", ORGANIZER_STATES),
    _states("partner-apps-by-state", PARTNER_APPS_TOTAL, "Partner apps", APP_STATES),
    HistoryChart(
        "daily-totals",
        "Totals, counted each day",
        CLUBS_TOTAL.name,
        "Total",
        series_label="Clubs",
        also=(
            (EVENTS_TOTAL.name, "Events"),
            (WEBHOOK_ENDPOINTS_TOTAL.name, "Webhook endpoints"),
        ),
    ),
    HistoryChart(
        "exports-waiting",
        DATA_EXPORTS_WAITING.title,
        DATA_EXPORTS_WAITING.name,
        "Data exports",
        series_label="Waiting",
    ),
    HistoryChart(
        "oldest-export-age",
        OLDEST_DATA_EXPORT_AGE.title,
        OLDEST_DATA_EXPORT_AGE.name,
        "Age",
        series_label="Oldest data export",
    ),
)


# The builds of the data exports

BUILD_TASK: Final = "apps.exports.tasks.build_data_export"


def _builds(view: View) -> dict[str, Any]:
    """From what the worker counted of the task (#807), because no row says it:
    a download or a new request deletes the export. The Tasks tab has the same
    numbers for all staff. They are runs, not exports: a run that finds nothing to
    build also ends without an error."""
    names = [TASKS_ENDED.name, TASK_SECONDS.name, *(m.name for m, _ in TASK_COUNTS)]
    totals = view.need(
        "export_builds", lambda: services.read_totals(names, view.time_range)
    )
    # The counts of a task store no zeros. This metric does, so without any row of
    # it nothing was counted (OD21).
    if not any(name == TASKS_ENDED.name for name, _ in totals):
        raise Unavailable

    def count(metric: Metric) -> str:
        return f"{totals.get((metric.name, BUILD_TASK), 0):,.0f}"

    average = average_seconds(totals, BUILD_TASK)
    return {
        "rows": [
            ("Runs that ended without an error", count(TASK_SUCCESSES)),
            ("Runs that failed", count(TASK_FAILURES)),
            ("Runs that never finished", count(TASK_UNFINISHED)),
            (
                "Average time of a run",
                "none ended" if average is None else value_text(Unit.SECONDS, average),
            ),
        ],
        "whole_days": view.time_range is TimeRange.YEAR,
    }


SECTIONS: Final = (
    Section(
        "Data export builds",
        VIEW_ACCOUNTS,
        "admin/operations/export_builds.html",
        _builds,
        uses_range=True,
    ),
)
