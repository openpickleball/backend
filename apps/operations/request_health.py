"""What the Requests tab shows about the web (#808).

Two sources (ADR 0165):

- the counters of the web (``config.request_counters``), which live for 6
  hours in Valkey. One read of them serves the whole page;
- the stored samples of the same counts, for the charts and the rankings.

All staff may not see how many people sign in, only how fast that area
answers and how often it fails (OD32). So the totals here leave it out, its
errors are shown and judged by their number alone, and its response times are
the ends of ranges, which do not change with the number of requests.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Final

from apps.charts.components import (
    ChartKind,
    ChartSeries,
    Point,
    RankingChart,
    RankingRow,
    Status,
    Threshold,
    value_text,
)
from apps.operations import registry
from apps.operations.collectors import (
    COUNTED_AREAS,
    OPERATION_ERRORS,
    OPERATION_SLOW,
    PARTNER_ERRORS,
    PARTNER_FIELD_ERRORS,
    RATE_LIMITED_ANSWERS,
    REQUEST_TIMES,
    REQUESTS_BY_RESULT,
    SERVER_ERRORS,
    SIGN_IN_TIMES,
    WEB_AT_ONCE,
    WEB_BUSY,
    WEB_COUNTS,
    WEB_RESTARTS,
    highest,
)
from apps.operations.dashboard import (
    Drawn,
    Finding,
    HistoryChart,
    Runbook,
    Unavailable,
    View,
)
from apps.operations.percentiles import percentile_line
from apps.operations.registry import ALL_STAFF, Cadence, Metric, Unit
from apps.operations.thresholds import (
    ERRORS_PROBLEM,
    ERRORS_WARNING,
    FULL_PROBLEM,
    FULL_WARNING,
    SIGN_IN_ERRORS_PROBLEM,
    SIGN_IN_ERRORS_WARNING,
)
from config import request_counters, response_times
from config.request_counters import Area, Result

if TYPE_CHECKING:
    from apps.operations.services import Series

SHOWN: Final = 10
_WINDOW: Final = Cadence.FIVE_MINUTES.value
# Three whole windows and the one that is going on, so 15 to 20 minutes.
_PAST: Final = "about the past 15 minutes"
_AREAS: Final = {
    Area.APP: "App API",
    Area.PARTNER: "Partner API",
    Area.SIGN_IN: "Sign-in",
    Area.PUBLIC: "Public",
    Area.ADMIN: "Admin",
    Area.OTHER: "Other",
}
_RESULTS: Final = {
    Result.SUCCESS: "Success (2xx)",
    Result.REDIRECT: "Redirect (3xx)",
    Result.REFUSED: "Refused (4xx)",
    Result.SERVER_ERROR: "Server error (5xx)",
}
_PREFIXES: Final = {metric.name: prefix for metric, prefix in WEB_COUNTS}


# The counters


@dataclass(frozen=True, slots=True)
class _Counted:
    """What Valkey holds. ``recent`` adds up the hours without a sample yet,
    or is None when it is not known which those are."""

    now: Counter[str]
    # The most of one second, which no sum may hide.
    at_once: int
    processes: int | None
    recent: Counter[str] | None


def _counted(view: View) -> _Counted:
    """The page's one read of the counters."""
    from apps.operations import services

    if not view.cache_answers:
        raise Unavailable
    stored = view.check(
        "stored_request_hours",
        lambda: services.windows_without_hour(SERVER_ERRORS.name, view.now),
    )
    missing = stored.value or []
    # The last three whole 5 minutes, and the one that is going on.
    newest = registry.floor(view.now, _WINDOW)
    past = [newest - n * _WINDOW for n in range(4)]
    starts = sorted({*missing, *past})

    def read() -> _Counted:
        windows = dict(
            zip(
                starts,
                request_counters.read_counts([at.timestamp() for at in starts]),
                strict=True,
            )
        )
        now = [windows[at] for at in past]
        return _Counted(
            now=_added(now),
            at_once=max(highest(one, "on") or 0 for one in now),
            processes=max(highest(one, "up") or 0 for one in now) or None,
            recent=_added([windows[at] for at in missing]) if stored.ok else None,
        )

    return view.need("request_counters", read, database=False)


def _added(windows: Sequence[dict[str, int]]) -> Counter[str]:
    total: Counter[str] = Counter()
    for window in windows:
        total.update(window)
    return total


# Now


def _requests(now: Counter[str]) -> tuple[int, int]:
    """The requests and the server errors, without the sign-in area."""
    total = sum(now[f"result:{a}:{result}"] for a in COUNTED_AREAS for result in Result)
    failed = sum(now[f"result:{a}:{Result.SERVER_ERROR}"] for a in COUNTED_AREAS)
    return total, failed


def _sign_in_errors(now: Counter[str]) -> int:
    return now[f"result:{Area.SIGN_IN}:{Result.SERVER_ERROR}"]


def _share(part: float, whole: float) -> float:
    return 100 * part / whole if whole else 0


def _percent(share: float) -> str:
    return value_text(Unit.PERCENT, share)


def _errors_text(now: Counter[str]) -> str:
    total, failed = _requests(now)
    sign_in = f"{_sign_in_errors(now):,} in the sign-in area"
    if not total:
        return f"no requests outside sign-in, and {sign_in}"
    return (
        f"{failed:,} of {total:,} requests outside sign-in "
        f"({_percent(_share(failed, total))}), and {sign_in}"
    )


def server_errors_text(view: View) -> str:
    now = _counted(view).now
    return _errors_text(now) if now["looks"] else "not known"


def busy_text(view: View) -> str:
    now = _counted(view).now
    if not now["looks"]:
        return "not known"
    return _percent(_share(now["busy"], now["looks"]))


def at_once_text(view: View) -> str:
    found = _counted(view)
    if not found.now["looks"]:
        return "not known"
    if found.processes is None:
        return f"{found.at_once:,}"
    word = "process" if found.processes == 1 else "processes"
    return f"{found.at_once:,}, with {found.processes:,} web {word}"


def judge(view: View) -> Finding:
    now = _counted(view).now
    if not now["looks"]:
        return Finding(
            Status.WARNING,
            f"The web counted nothing in {_PAST}.",
            Runbook.WEB_SERVER,
        )
    problems, warnings = [], []
    total, failed = _requests(now)
    share = _share(failed, total)
    text = f"{failed:,} of {total:,} requests outside sign-in ended in a server error."
    if share >= ERRORS_PROBLEM[0] and failed >= ERRORS_PROBLEM[1]:
        problems.append(text)
    elif share >= ERRORS_WARNING[0] and failed >= ERRORS_WARNING[1]:
        warnings.append(text)
    sign_in = _sign_in_errors(now)
    text = f"Server errors in the sign-in area: {sign_in:,}."
    if sign_in >= SIGN_IN_ERRORS_PROBLEM:
        problems.append(text)
    elif sign_in >= SIGN_IN_ERRORS_WARNING:
        warnings.append(text)
    busy = _share(now["busy"], now["looks"])
    text = f"The web processes are {_percent(busy)} busy."
    if busy >= FULL_PROBLEM:
        problems.append(text)
    elif busy >= FULL_WARNING:
        warnings.append(text)
    if timeouts := now["timeouts"]:
        warnings.append(f"Requests that ran over the time limit: {timeouts:,}.")
    if found := problems or warnings:
        return Finding(
            Status.PROBLEM if problems else Status.WARNING,
            " ".join(found),
            Runbook.WEB_SERVER,
        )
    return Finding(Status.OK, f"Server errors in {_PAST}: {_errors_text(now)}.")


# Rankings


def _ranked(view: View, *metrics: Metric) -> dict[str, Any]:
    """What each label adds up to in the page's time range, most first.

    The hours that no sample holds yet come from the counters.
    """
    from apps.operations.services import TimeRange, read_totals

    names = [metric.name for metric in metrics]
    totals = Counter(
        view.need(
            f"request_totals_{names[0]}", lambda: read_totals(names, view.time_range)
        )
    )
    whole_days = view.time_range is TimeRange.YEAR
    recent: Counter[str] | None = Counter()
    if not whole_days:
        try:
            recent = _counted(view).recent
        except Unavailable:
            recent = None
    for metric in metrics:
        for label in metric.labels:
            count = (recent or Counter())[f"{_PREFIXES[metric.name]}{label}"]
            totals[metric.name, label] += count
    return {
        "ranked": {
            name: [
                (label, count)
                for (metric, label), count in totals.most_common()
                if metric == name and count
            ][:SHOWN]
            for name in names
        },
        "whole_days": whole_days,
        "newest_missing": recent is None,
    }


def operations(view: View) -> dict[str, Any]:
    """The operations with the most server errors and slow requests (OD5)."""
    found = _ranked(view, OPERATION_ERRORS, OPERATION_SLOW)

    def chart(id: str, title: str, x_label: str, metric: Metric) -> RankingChart:
        rows = found["ranked"][metric.name]
        return RankingChart(
            id=id,
            title=title,
            unit=Unit.COUNT,
            x_label=x_label,
            ranked=[RankingRow(label, count) for label, count in rows],
        )

    return found | {
        "errors": chart(
            "operation-errors", "Most server errors", "Server errors", OPERATION_ERRORS
        ),
        "slow": chart(
            "operation-slow",
            "Most requests over a second",
            "Requests over a second",
            OPERATION_SLOW,
        ),
    }


def partner_errors(view: View) -> dict[str, Any]:
    """Why partner requests were refused, for all partners together (OD3)."""
    found = _ranked(view, PARTNER_ERRORS, PARTNER_FIELD_ERRORS)

    def rows(metric: Metric) -> list[tuple[str, str]]:
        return [(name, f"{n:,.0f}") for name, n in found["ranked"][metric.name]]

    return found | {
        "codes": rows(PARTNER_ERRORS),
        "field_codes": rows(PARTNER_FIELD_ERRORS),
    }


# Charts


def _each(
    found: "Sequence[Series]", value: Callable[[dict[str, float]], float | None]
) -> tuple[Point, ...]:
    """One number for each step, worked out from the numbers of all series.
    A step without any number stays a gap."""
    points = []
    for step in zip(*(one.points for one in found), strict=False):
        known = {
            one.label: point.value
            for one, point in zip(found, step, strict=True)
            if point.value is not None
        }
        points.append(
            Point(
                step[0].at,
                value(known) if known else None,
                any(point.incomplete for point in step),
            )
        )
    return tuple(points)


def _per_minute(found: "Sequence[Series]") -> list[ChartSeries]:
    """The samples are averages of 5 minutes, for a step of any length."""
    minutes = _WINDOW / timedelta(minutes=1)
    return [
        ChartSeries(
            _RESULTS[Result(one.label)],
            tuple(
                Point(
                    point.at,
                    None if point.value is None else point.value / minutes,
                    point.incomplete,
                )
                for point in one.points
            ),
        )
        for one in found
    ]


def _error_rate(found: "Sequence[Series]") -> list[ChartSeries]:
    def rate(counts: dict[str, float]) -> float | None:
        total = sum(counts.values())
        return _share(counts.get(Result.SERVER_ERROR, 0), total) if total else None

    return [ChartSeries("Server errors", _each(found, rate))]


def _percentile_by_area(share: float, found: "Sequence[Series]") -> list[ChartSeries]:
    return [
        percentile_line(
            _AREAS[area],
            [one for one in found if one.label.startswith(f"{area}.")],
            share,
        )
        for area in COUNTED_AREAS
    ]


def _sign_in(found: "Sequence[Series]") -> list[ChartSeries]:
    return [
        percentile_line(
            f"p{share * 100:.0f} at most",
            found,
            share,
            response_times.percentile_at_most,
        )
        for share in (0.5, 0.95)
    ]


def _by_area(found: "Sequence[Series]") -> list[ChartSeries]:
    return [ChartSeries(_AREAS[Area(one.label)], one.points) for one in found]


def _at_once(found: "Sequence[Series]") -> list[ChartSeries]:
    """A process says that it is there every 30 seconds. While each one ends
    before that, the number of processes is not known, and the most requests
    at once must still show."""
    longest = max(found, key=lambda one: len(one.points))
    return [
        ChartSeries(
            one.label,
            (
                *one.points,
                *(Point(p.at, None) for p in longest.points[len(one.points) :]),
            ),
        )
        for one in found
    ]


CHARTS: Final = (
    HistoryChart(
        "requests-per-minute",
        "Requests per minute by result, without sign-in",
        REQUESTS_BY_RESULT.name,
        "Requests per minute",
        on_overview=True,
        kind=ChartKind.STACKED_BARS,
        drawn=Drawn(Unit.COUNT, _per_minute),
    ),
    HistoryChart(
        "error-rate",
        "Share of requests that end in a server error, without sign-in",
        REQUESTS_BY_RESULT.name,
        "Share of requests",
        drawn=Drawn(Unit.PERCENT, _error_rate),
    ),
    HistoryChart(
        "response-time-p50",
        "Response time by area: about p50",
        REQUEST_TIMES.name,
        "Response time",
        drawn=Drawn(Unit.SECONDS, partial(_percentile_by_area, 0.5)),
    ),
    HistoryChart(
        "response-time-p95",
        "Response time by area: about p95",
        REQUEST_TIMES.name,
        "Response time",
        drawn=Drawn(Unit.SECONDS, partial(_percentile_by_area, 0.95)),
    ),
    HistoryChart(
        "sign-in-response-time",
        "Response time of the sign-in area",
        SIGN_IN_TIMES.name,
        "Response time",
        # The counts need a permission. The ends of the ranges do not tell them.
        drawn=Drawn(Unit.SECONDS, _sign_in, seen_by=ALL_STAFF),
    ),
    HistoryChart(
        "server-errors-by-area",
        "Server errors by area",
        SERVER_ERRORS.name,
        "Server errors",
        kind=ChartKind.STACKED_BARS,
        drawn=Drawn(Unit.COUNT, _by_area),
    ),
    HistoryChart(
        "rate-limited-by-area",
        "429 answers by area, without sign-in",
        RATE_LIMITED_ANSWERS.name,
        "Answers",
        kind=ChartKind.STACKED_BARS,
        drawn=Drawn(Unit.COUNT, _by_area),
    ),
    HistoryChart(
        "web-busy",
        "How busy the web processes are",
        WEB_BUSY.name,
        "Time in use",
        series_label="Web",
        threshold=lambda: Threshold(FULL_WARNING, "Almost full"),
    ),
    HistoryChart(
        "web-at-once",
        "Most requests at once, and web processes",
        WEB_AT_ONCE.name,
        "Number",
        drawn=Drawn(Unit.COUNT, _at_once),
    ),
    HistoryChart(
        "web-restarts",
        "Restarts and timeouts of the web processes",
        WEB_RESTARTS.name,
        "Number",
        kind=ChartKind.STACKED_BARS,
    ),
)
