"""What the Services tab shows about the services OPEN does not run (#820).

Two sources (ADR 0165):

- the state of each service, from the calls that OPEN makes anyway
  (``config.service_calls``). One read of it serves the whole page;
- the stored samples of the same calls, for the charts.

Nothing here calls a service (OD31). The breached password check shows less
than the others, because its last call is when somebody set a password: only
whether it works, and no time, count, result, or chart (OD32). Push shows one
total, and no push service is named, because the maker of a browser
describes the player's device.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings

from apps.charts.components import ChartKind, ChartSeries, Point, Status
from apps.operations.collectors import (
    CHARTED_SERVICES,
    SERVICE_CALL_TIMES,
    SERVICE_CALLS,
)
from apps.operations.dashboard import (
    Drawn,
    Finding,
    HistoryChart,
    Runbook,
    Unavailable,
    View,
    time_text,
)
from apps.operations.registry import Unit
from apps.operations.thresholds import (
    PASSWORDS_QUIET_AFTER,
    SERVICE_PROBLEM,
    SERVICE_QUIET_AFTER,
    SERVICE_WARNING,
)
from config import response_times, service_calls
from config.service_calls import Result, Service, State

if TYPE_CHECKING:
    from apps.operations.services import Series


@dataclass(frozen=True, slots=True)
class _About:
    """The fixed texts of one service."""

    title: str
    # What people notice while it is down.
    effect: str
    link: str
    # Empty for push: the runbook lists the pages of the push services.
    status_page: str = ""
    # Whether anyone outside OPEN notices. If not, it is never a problem.
    noticed: bool = True


_ABOUT: Final = {
    Service.EMAIL: _About(
        "Email (Resend)",
        "Sign-up, password reset, and match emails arrive late. After five "
        "retries OPEN gives an email up.",
        "Status of Resend",
        "https://resend-status.com/",
    ),
    Service.PICTURES: _About(
        "Pictures (DigitalOcean Spaces)",
        "Profile and Club pictures do not load, and nobody can upload one.",
        "Status of DigitalOcean",
        "https://status.digitalocean.com/",
    ),
    Service.PASSWORDS: _About(
        "Breached password check (Have I Been Pwned)",
        "Nobody notices. OPEN accepts new passwords without this check.",
        "Status of Have I Been Pwned",
        "https://status.haveibeenpwned.com/",
        noticed=False,
    ),
    Service.PUSH: _About(
        "Push notifications",
        "Phones and browsers get no notifications. Players still see them in the app.",
        "Status of the push services",
    ),
    Service.STATUS_CHECKS: _About(
        "Status checks (GitHub)",
        "Players and partners notice nothing. OPEN cannot tell whether the "
        "public status page is still being checked.",
        "Status of GitHub",
        "https://www.githubstatus.com/",
        noticed=False,
    ),
}
_RESULTS: Final = {
    Result.SUCCESS: "Success",
    Result.REFUSED: "Refused by the service",
    Result.RATE_LIMITED: "Rate limited",
    Result.SERVER_ERROR: "Server error",
    Result.TIMEOUT: "No answer in time",
    Result.NO_CONNECTION: "Could not connect",
}
# The only words for the breached password check (OD32).
_PASSWORD_WORDS: Final = {
    Status.OK: "Working",
    Status.WARNING: "Failing",
    Status.QUIET: "No calls in the past 7 days",
}


# Now


def _states(view: View) -> dict[Service, State]:
    """The page's one read of the state."""
    if not view.cache_answers:
        raise Unavailable
    return view.need("service_state", service_calls.read_state, database=False)


def _status(service: Service, state: State, view: View) -> Status:
    if not service_calls.is_on(service):
        return Status.OFF
    limit = (
        PASSWORDS_QUIET_AFTER if service is Service.PASSWORDS else SERVICE_QUIET_AFTER
    )
    if state.last is None or view.now - _time(state.last) > limit:
        return Status.QUIET
    if state.failures >= SERVICE_PROBLEM and _ABOUT[service].noticed:
        return Status.PROBLEM
    return Status.WARNING if state.failures >= SERVICE_WARNING else Status.OK


def _time(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


@dataclass(frozen=True, slots=True)
class ServiceTile:
    id: str
    title: str
    status: Status
    word: str
    effect: str
    link: str
    href: str
    # Always empty for the breached password check.
    last_success: str = ""
    # Only while it is failing.
    last_result: str = ""


def services_now(view: View) -> dict[str, Any]:
    states = _states(view)
    return {"tiles": [_tile(service, states[service], view) for service in Service]}


def _tile(service: Service, state: State, view: View) -> ServiceTile:
    about = _ABOUT[service]
    status = _status(service, state, view)
    runbook: str = settings.OPERATIONS_RUNBOOK_URL
    last_success = last_result = ""
    word = status.word
    if service is Service.PASSWORDS:
        word = _PASSWORD_WORDS[status]
    else:
        at = None if state.success is None else _time(state.success)
        last_success = time_text(at, view, none="none in the last 30 days")
        if status in (Status.WARNING, Status.PROBLEM) and state.result is not None:
            last_result = _RESULTS[state.result]
    return ServiceTile(
        id=f"service-{service.replace('_', '-')}",
        title=about.title,
        status=status,
        word=word,
        effect=about.effect,
        link=about.link,
        href=about.status_page
        or (f"{runbook}#{Runbook.OUTSIDE_SERVICE}" if runbook else ""),
        last_success=last_success,
        last_result=last_result,
    )


def judge(view: View) -> Finding:
    states = _states(view)
    found = {service: _status(service, states[service], view) for service in Service}
    failing = [
        _ABOUT[service].title
        for status in (Status.PROBLEM, Status.WARNING)
        for service in Service
        if found[service] is status
    ]
    if failing:
        worst = Status.PROBLEM if Status.PROBLEM in found.values() else Status.WARNING
        return Finding(
            worst, f"Failing: {', '.join(failing)}.", Runbook.OUTSIDE_SERVICE
        )
    counts = Counter(found.values())
    words = {
        Status.OK: "working",
        Status.OFF: "off",
        Status.QUIET: "with no recent calls",
    }
    # The first of the three that there is decides, so nothing called or all
    # off is never OK.
    parts = [f"{counts[one]} {word}" for one, word in words.items() if counts[one]]
    status = next(one for one in (Status.OK, Status.QUIET, Status.OFF) if counts[one])
    return Finding(status, f"{', '.join(parts)}.")


# Charts


def _by_result(found: "Sequence[Series]") -> list[ChartSeries]:
    return [ChartSeries(_RESULTS[Result(one.label)], one.points) for one in found]


def _percentile_line(share: float) -> "Callable[[Sequence[Series]], ChartSeries]":
    def line(found: "Sequence[Series]") -> ChartSeries:
        # Every range of a step is stored together. Only made-up history may
        # lack some, and then the newest step can be missing from one.
        steps = zip(*(one.points for one in found), strict=False)
        labels = [one.label for one in found]
        return ChartSeries(
            f"about p{share * 100:.0f}",
            tuple(
                Point(
                    step[0].at,
                    response_times.percentile(
                        {
                            label: point.value or 0
                            for label, point in zip(labels, step, strict=True)
                        },
                        share,
                    ),
                    any(point.incomplete for point in step),
                )
                for step in steps
            ),
        )

    return line


def _percentiles(found: "Sequence[Series]") -> list[ChartSeries]:
    """OD30: worked out from the counts of the whole step."""
    return [_percentile_line(share)(found) for share in (0.5, 0.95)]


def _charts(service: Service, title: str) -> tuple[HistoryChart, HistoryChart]:
    name = service.replace("_", "-")
    return (
        HistoryChart(
            f"{name}-results",
            f"{title}: calls by result",
            SERVICE_CALLS[service].name,
            "Calls",
            kind=ChartKind.STACKED_BARS,
            drawn=Drawn(Unit.COUNT, _by_result),
        ),
        HistoryChart(
            f"{name}-times",
            f"{title}: response time",
            SERVICE_CALL_TIMES[service].name,
            "Response time",
            drawn=Drawn(Unit.SECONDS, _percentiles),
        ),
    )


CHARTS: Final = tuple(
    chart for service, title in CHARTED_SERVICES for chart in _charts(service, title)
)
