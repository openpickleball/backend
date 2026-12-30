"""How the Operations dashboard is put together (#806, ADR 0165).

A tab is made of parts: facts (rows of a table), sections (anything else,
with a template of its own), and history charts. Each part says who may
see it (OD26), and ``may_see`` is the one place that decides. A tab has no
permission of its own: a person sees it when they may see one of its
parts, and the parts they may not see are left out.

Every read goes through ``View.check``, so one that fails shows
"unavailable" and leaves the rest of the page alone. The log gets the
check's name and the exception's class only.

``apps.operations.tabs`` lists the tabs. ``docs/operations-dashboard.md``
shows how to add to them. This module loads no model until a page is read.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.utils.timesince import timesince

from apps.charts.components import (
    UNAVAILABLE,
    ChartKind,
    ChartSeries,
    Marker,
    Point,
    Status,
    StatusTile,
    Threshold,
    TimeChart,
)
from apps.operations import registry
from apps.operations.registry import ALL_STAFF, SUPERUSERS, Cadence, Combine, Unit
from apps.operations.thresholds import SAMPLES_LATE_AFTER

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.operations.services import Series, TimeRange, Usual
    from config.operations import Check, WorkerHeartbeat

# How long a refresh may show a check that only a page load runs.
KEPT_SECONDS: Final = 3600


class Unavailable(Exception):
    """A part needs a check that failed. The check has logged it."""


def may_see(user: "_User", seen_by: str) -> bool:
    """Whether a staff member may see a part or a metric (OD26)."""
    if seen_by == ALL_STAFF:
        return True
    if seen_by == SUPERUSERS:
        return user.is_superuser
    return user.has_perm(seen_by)


class View:
    """One request for a page: who asks, for which range, and what was read.

    Each check runs once, and every part that needs it shares the result.
    So a Valkey that does not answer costs one timeout, not several.
    ``background`` is a timed refresh, which repeats no expensive check.
    """

    def __init__(
        self,
        user: "_User",
        time_range: "TimeRange",
        *,
        background: bool = False,
        now: datetime | None = None,
    ) -> None:
        self.user = user
        self.time_range = time_range
        self.background = background
        self.now = timezone.now() if now is None else now
        self._checks: dict[str, Check[Any]] = {}

    def may_see(self, seen_by: str) -> bool:
        return may_see(self.user, seen_by)

    def check[T](
        self, name: str, read: Callable[[], T], *, database: bool = True
    ) -> "Check[T]":
        """The result of ``read``, which runs once for each ``name``.

        ``database`` runs it in a transaction of its own, under the
        statement timeout. False is for a read that waits on another
        service, so no transaction stays open meanwhile.
        """
        from config import operations

        if name not in self._checks:
            self._checks[name] = operations.run_check(
                name, operations.db_check(read) if database else read
            )
        return self._checks[name]

    def need[T](self, name: str, read: Callable[[], T], *, database: bool = True) -> T:
        """The value of ``check``, or ``Unavailable`` when it failed."""
        check = self.check(name, read, database=database)
        if not check.ok:
            raise Unavailable
        # ``value`` is None when that is what ``read`` returned.
        return check.value  # type: ignore[return-value]

    # What several parts share

    @property
    def stored_heartbeat(self) -> "Check[object]":
        """The page's one read of the cache, which also tells if it works."""
        from config import operations

        return self.check(
            "worker_heartbeat", operations._read_heartbeat, database=False
        )

    @property
    def cache_answers(self) -> bool:
        return self.stored_heartbeat.ok

    @property
    def heartbeat(self) -> "WorkerHeartbeat | None":
        from config import operations

        if not self.cache_answers:
            raise Unavailable
        stored = self.stored_heartbeat.value
        return self.need(
            "worker_heartbeat_value",
            lambda: operations.parse_heartbeat(stored),
            database=False,
        )

    @property
    def latest_samples(self) -> dict[tuple[str, str], tuple[datetime, float]]:
        """The newest value of each series, none from old samples (OD25)."""
        from apps.operations import services

        names = [metric.name for metric in registry.metrics()]
        since = self.now - SAMPLES_LATE_AFTER
        return self.need("latest_samples", lambda: services.read_latest(names, since))

    @property
    def usual_ranges(self) -> "Check[Usual]":
        """What is usual at each hour of the day, for every metric that can
        have it: an hourly total without labels (#816)."""
        from apps.operations import services

        names = [
            metric.name
            for metric in registry.metrics()
            if metric.cadence is Cadence.HOUR
            and metric.combine is Combine.TOTAL
            and metric.labels == ("",)
        ]
        return self.check("usual_ranges", lambda: services.read_usual(names, self.now))

    @property
    def last_sample_at(self) -> "Check[datetime | None]":
        from apps.operations import services

        return self.check("last_sample_at", services.last_sample_at)

    @property
    def samples_are_late(self) -> bool:
        """OD25, also when there is none. Not when it cannot be known."""
        last = self.last_sample_at
        return last.ok and (
            last.value is None or self.now - last.value > SAMPLES_LATE_AFTER
        )


# Text


def ago(at: datetime, view: View) -> str:
    return f"{timesince(at, view.now)} ago"


def time_text(at: datetime | None, view: View, *, none: str) -> str:
    if at is None:
        return none
    return f"{at:%Y-%m-%d %H:%M} UTC ({ago(at, view)})"


def known[T](read: Callable[[], T]) -> T | Unavailable:
    """What ``read`` returns, or that it failed, for a judge to go on.

    A judge that uses two reads must not let one that failed hide what
    the other one proves.
    """
    try:
        return read()
    except Unavailable as failed:
        return failed


# Checks that a refresh does not repeat


@dataclass(frozen=True, slots=True)
class Kept[T]:
    """A check's result, and when it ran. No time means that none is kept."""

    value: T | None
    ok: bool
    checked_at: datetime | None


def kept_check[T](
    view: View, name: str, read: Callable[[], T], *, database: bool = True
) -> Kept[T]:
    """Run an expensive check on a page load, and only show it on a refresh.

    The result stays in the cache for an hour, under a key from code. It
    may hold names from code, times, counts, and flags, never anything
    that names a person or a record (OD3).
    """
    key = f"operations:kept:{name}"
    if not view.background:
        check = view.check(name, read, database=database)
        kept = (check.value, check.ok, view.now)
        if view.cache_answers:
            view.check(
                f"keep_{name}",
                lambda: cache.set(key, kept, KEPT_SECONDS),
                database=False,
            )
        return Kept(*kept)
    if not view.cache_answers:
        return Kept(None, False, None)
    found = view.check(f"kept_{name}", lambda: cache.get(key), database=False)
    if not found.ok:
        return Kept(None, False, None)
    return Kept(None, True, None) if found.value is None else Kept(*found.value)


# The parts of a tab


class Runbook(StrEnum):
    """The headings of ``docs/runbook.md`` that a result links to."""

    OPERATIONS_PAGE = "4-the-staff-operations-page"
    EMAILS_LATE = "emails-are-late"
    EMAIL_BUDGET = "email-budget-warnings"
    WEBHOOKS_LATE = "webhook-events-arrive-late"
    RATINGS_LATE = "ratings-are-late"
    SCHEDULED_JOB = "a-scheduled-job-is-late-or-failing"
    RELEASE = "a-release-is-not-complete"
    STATUS_CHECKS = "the-status-page-checks-stopped"
    OUTSIDE_SERVICE = "an-outside-service-is-failing"
    WEB_SERVER = "the-web-server-is-slow-failing-or-full"
    DATA_STORES = "a-data-store-is-filling-up"
    SECURITY_SPIKE = "sign-in-failures-or-refused-requests-spike"
    BULK_VOID = "a-bulk-void-stopped-partway"
    COMMON_CAUSES = "common-causes"


@dataclass(frozen=True, slots=True)
class Finding:
    """Whether an area is well, with the reason in one line.

    ``runbook`` is the anchor of a heading in ``docs/runbook.md``.
    """

    status: Status
    reason: str
    runbook: str = ""


@dataclass(frozen=True, slots=True)
class Value:
    """The text of a fact, with an optional link beside it."""

    text: str
    href: str = ""
    link: str = ""


@dataclass(frozen=True, slots=True)
class Fact:
    """One row of a tab's table."""

    title: str
    seen_by: str
    read: Callable[[View], Value | str]


@dataclass(frozen=True, slots=True)
class FactRow:
    title: str
    value: Value


@dataclass(frozen=True, slots=True)
class Section:
    """A part with its own template, which gets what ``build`` returns."""

    title: str
    seen_by: str
    template: str
    build: Callable[[View], dict[str, Any]]
    # It follows the time range of the page, so the page shows the ranges, also
    # when it has no chart.
    uses_range: bool = False


@dataclass(frozen=True, slots=True)
class ShownSection:
    id: str
    title: str
    template: str
    available: bool
    context: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Drawn:
    """What a chart shows when that is not the stored series as they are.

    ``lines`` gets the series after they were combined for the time range,
    and ``unit`` is the unit of what it returns. ``seen_by`` replaces the
    permission of every metric of the chart, in one of two directions:

    - It opens a guarded metric, for lines that more people may see than the
      numbers behind them. Those lines must not tell the numbers. The privacy
      test wants a reason for each chart that it opens to all staff.
    - It guards more tightly than a metric does, for lines that tell more than
      that metric alone, such as the rated players (#815). That needs no reason.
      Without it, people would get lines from a part of the metrics.
    """

    unit: Unit
    lines: "Callable[[Sequence[Series]], list[ChartSeries]]"
    # Empty for who may see the metric.
    seen_by: str = ""


@dataclass(frozen=True, slots=True)
class HistoryChart:
    """The stored samples of one metric, as lines or stacked bars.

    Who may see it is the metric's own ``seen_by``, unless ``drawn`` has one.
    ``series_label`` names the line of a metric without labels. ``drawn`` works the lines out from
    the stored series, such as percentiles from counts in ranges.

    ``also`` adds more metrics without labels, each with the name of its line.
    They share the unit and the cadence of the first one, but each has its own
    ``seen_by``. A person gets the lines they may see, and nothing says that
    there are others (#814). So the title must name none of them. A metric with
    labels fits only when ``drawn`` works the lines out from all of them.

    ``usual`` adds the usual range at each hour of the day, as two more lines
    (#816). It is for an hourly total without labels, and shows only while a
    step is one hour: a longer step adds up hours that differ.

    ``markers`` returns more lines at one time than the releases, which every
    chart shows, such as a change of the engine (#812). Without them, when they
    cannot be read, the chart still shows.
    """

    id: str
    title: str
    metric: str
    y_label: str
    series_label: str = ""
    # A function, so the limit is read with the page.
    threshold: Callable[[], Threshold] | None = None
    on_overview: bool = False
    kind: ChartKind = ChartKind.LINE
    drawn: Drawn | None = None
    usual: bool = False
    also: tuple[tuple[str, str], ...] = ()
    # Whether one more reason than the permission hides a metric from this
    # person. It must never raise: every page asks it, for its links.
    hides: Callable[[str, View], bool] | None = None
    markers: Callable[[View], Sequence[Marker]] | None = None

    @property
    def metrics(self) -> tuple[str, ...]:
        """The name of each metric it draws."""
        return (self.metric, *(name for name, _ in self.also))

    def line_seen_by(self, metric: str) -> str:
        """Who may see the line of one metric."""
        if self.drawn is not None and self.drawn.seen_by:
            return self.drawn.seen_by
        return registry.get_metric(metric).seen_by

    @property
    def seen_by_any_of(self) -> tuple[str, ...]:
        """Who may see at least one of its lines."""
        return tuple(self.line_seen_by(name) for name in self.metrics)

    def for_viewer(self, view: View) -> "HistoryChart | None":
        """This chart with only the lines this person may see (OD26), or None
        when there is none."""
        lines = [(self.metric, self.series_label), *self.also]
        mine = [
            (name, label)
            for name, label in lines
            if view.may_see(self.line_seen_by(name))
            and not (self.hides and self.hides(name, view))
        ]
        if not mine:
            return None
        (metric, label), *others = mine
        return replace(self, metric=metric, series_label=label, also=tuple(others))

    @property
    def unit(self) -> Unit:
        if self.drawn is not None:
            return self.drawn.unit
        return registry.get_metric(self.metric).unit

    def _lines(self, found: "Sequence[Series]") -> list[ChartSeries]:
        if self.drawn is not None:
            return self.drawn.lines(found)
        names = {self.metric: self.series_label, **dict(self.also)}
        return [
            ChartSeries(one.label or names[one.metric.name] or self.title, one.points)
            for one in found
        ]

    def _usual_lines(self, one: "Series", usual: "Usual") -> list[ChartSeries]:
        """Nothing while no hour of the day has a usual range yet."""
        ranges = [
            usual.get((self.metric, point.at.astimezone(UTC).hour))
            for point in one.points
        ]
        if not any(ranges):
            return []
        return [
            ChartSeries(
                title,
                tuple(
                    Point(point.at, None if ends is None else ends[end], False)
                    for point, ends in zip(one.points, ranges, strict=True)
                ),
            )
            for end, title in enumerate(("Usual, low", "Usual, high"))
        ]

    def draw(
        self,
        series: "Iterable[Series]",
        markers: Sequence[Marker] = (),
        usual: "Usual | None" = None,
    ) -> TimeChart:
        found = list(series)
        lines = self._lines(found)
        if usual:
            lines += self._usual_lines(found[0], usual)
        return TimeChart(
            id=self.id,
            title=self.title,
            kind=self.kind,
            unit=self.unit,
            y_label=self.y_label,
            step=found[0].step,
            series=lines,
            threshold=None if self.threshold is None else self.threshold(),
            markers=markers,
        )

    def unavailable(self) -> TimeChart:
        return TimeChart(
            id=self.id,
            title=self.title,
            kind=self.kind,
            unit=self.unit,
            y_label=self.y_label,
            step=timedelta(minutes=5),
            series=[ChartSeries(self.title, ())],
            available=False,
        )


@dataclass(frozen=True, slots=True)
class Tab:
    """One area of the dashboard.

    ``judge`` gives its status, on its tile and at its top. It sees every
    check, so it must not tell a person about a part they may not see: ask
    ``view.may_see`` first when the parts have different permissions.
    """

    slug: str
    title: str
    judge: Callable[[View], Finding] | None = None
    facts: tuple[Fact, ...] = ()
    sections: tuple[Section, ...] = ()
    charts: tuple[HistoryChart, ...] = ()
    facts_title: str = "Now"
    note: str = ""

    def for_viewer(self, view: View) -> "Tab":
        """This tab with only the parts this person may see (OD26)."""
        return replace(
            self,
            facts=tuple(p for p in self.facts if view.may_see(p.seen_by)),
            sections=tuple(p for p in self.sections if view.may_see(p.seen_by)),
            charts=_visible_charts(self.charts, view),
        )

    def visible_to(self, view: View) -> bool:
        mine = self.for_viewer(view)
        return bool(mine.facts or mine.sections or mine.charts)

    def find(self, view: View) -> Finding | None:
        """The judge's finding. One that fails is unavailable."""
        if self.judge is None:
            return None
        judge = self.judge
        return _part(f"{self.slug}-status", lambda: judge(view)) or Finding(
            Status.UNAVAILABLE, "A check of this area failed.", Runbook.OPERATIONS_PAGE
        )

    def read_facts(self, view: View) -> list[FactRow]:
        return [FactRow(fact.title, _read_fact(fact, view)) for fact in self.facts]

    def read_sections(self, view: View) -> list[ShownSection]:
        return [_read_section(section, view) for section in self.sections]


def _part[T](title: str, read: Callable[[], T]) -> T | None:
    """What ``read`` returns, or None when it fails.

    The log names it by its title, unless a check it needs has failed and
    said so already.
    """
    from config import operations

    def quietly() -> T | None:
        try:
            return read()
        except Unavailable:
            return None

    return operations.run_check(slugify(title).replace("-", "_"), quietly).value


def _read_fact(fact: Fact, view: View) -> Value:
    value = _part(fact.title, lambda: fact.read(view))
    if value is None:
        return Value(UNAVAILABLE)
    return Value(value) if isinstance(value, str) else value


def _read_section(section: Section, view: View) -> ShownSection:
    context = _part(section.title, lambda: section.build(view))
    return ShownSection(
        id=slugify(section.title),
        title=section.title,
        template=section.template,
        available=context is not None,
        context=context or {},
    )


def _visible_charts(
    charts: Iterable[HistoryChart], view: View
) -> tuple[HistoryChart, ...]:
    mine = (chart.for_viewer(view) for chart in charts)
    return tuple(chart for chart in mine if chart is not None)


def draw_charts(charts: Iterable[HistoryChart], view: View) -> list[TimeChart]:
    """The charts of one page, all read in one call, with the releases. Only the
    lines that this person may see."""
    from apps.operations import releases, services

    charts = _visible_charts(charts, view)
    if not charts:
        return []
    names = [name for chart in charts for name in chart.metrics]
    found = view.check("history", lambda: services.read_series(names, view.time_range))
    if found.value is None:
        return [chart.unavailable() for chart in charts]
    history = found.value
    markers = releases.page_markers(view)

    def more_markers(chart: HistoryChart) -> Sequence[Marker]:
        if chart.markers is None:
            return ()
        return _part(f"markers-{chart.id}", partial(chart.markers, view)) or ()

    def usual(chart: HistoryChart) -> "Usual | None":
        # Without it, when it cannot be read, the chart still shows.
        if not chart.usual or history[chart.metric][0].step != Cadence.HOUR.value:
            return None
        return view.usual_ranges.value

    def lines(chart: HistoryChart) -> "list[Series]":
        return [one for name in chart.metrics for one in history[name]]

    return [
        _part(
            f"chart-{chart.id}",
            partial(
                chart.draw,
                lines(chart),
                (*markers, *more_markers(chart)),
                usual(chart),
            ),
        )
        or chart.unavailable()
        for chart in charts
    ]


# A whole page

OVERVIEW: Final = "Overview"
_RANGE_TITLES: Final = {
    "24h": "24 hours",
    "7d": "7 days",
    "30d": "30 days",
    "13m": "13 months",
}


@dataclass(frozen=True, slots=True)
class Link:
    title: str
    href: str
    # An element id keeps the keyboard focus on a link over a swap.
    id: str = ""
    current: bool = False


@dataclass(frozen=True, slots=True)
class Page:
    """What ``templates/admin/operations/panel.html`` shows."""

    title: str
    # The address of the panel, which a refresh asks for again.
    url: str
    now: datetime
    last_sample: "Check[datetime | None]"
    samples_are_late: bool
    samples_runbook_href: str
    tabs: list[Link]
    ranges: list[Link]
    links: list[Link]
    charts: list[TimeChart]
    tiles: list[StatusTile] = field(default_factory=list)
    finding: Finding | None = None
    runbook_href: str = ""
    note: str = ""
    facts_title: str = ""
    facts: list[FactRow] = field(default_factory=list)
    sections: list[ShownSection] = field(default_factory=list)

    @property
    def samples_late_minutes(self) -> int:
        return int(SAMPLES_LATE_AFTER.total_seconds() // 60)


def page_url(slug: str, time_range: "TimeRange") -> str:
    """The address of a tab, or of the overview for an empty ``slug``."""
    from apps.operations.services import TimeRange

    path = (
        reverse("admin:operations_tab", args=[slug])
        if slug
        else reverse("admin:operations")
    )
    if time_range is TimeRange.DAY:
        return path
    return f"{path}?range={time_range.slug}"


def build_page(view: View, tabs: Sequence[Tab], slug: str = "") -> Page:
    """The overview, or one tab, with only what this person may see.

    An unknown tab is not found, and one they may not see is refused.
    """
    visible = [tab.for_viewer(view) for tab in tabs if tab.visible_to(view)]
    tab = next((tab for tab in visible if tab.slug == slug), None)
    if slug and tab is None:
        if any(tab.slug == slug for tab in tabs):
            raise PermissionDenied
        raise Http404
    charts = (
        [chart for one in visible for chart in one.charts if chart.on_overview]
        if tab is None
        else tab.charts
    )
    uses_range = charts or any(s.uses_range for s in (tab.sections if tab else ()))
    page = Page(
        title=OVERVIEW if tab is None else tab.title,
        url=page_url(slug, view.time_range),
        now=view.now,
        last_sample=view.last_sample_at,
        samples_are_late=view.samples_are_late,
        samples_runbook_href=_runbook_href(Runbook.OPERATIONS_PAGE),
        tabs=_tab_links(visible, slug, view),
        ranges=_range_links(slug, view) if uses_range else [],
        links=_outside_links(),
        charts=draw_charts(charts, view),
    )
    if tab is None:
        return replace(page, tiles=[_tile(one, view) for one in visible])
    finding = tab.find(view)
    return replace(
        page,
        finding=finding,
        runbook_href=_runbook_href(finding.runbook if finding else ""),
        note=tab.note,
        facts_title=tab.facts_title,
        facts=tab.read_facts(view),
        sections=tab.read_sections(view),
    )


def _tile(tab: Tab, view: View) -> StatusTile:
    finding = tab.find(view) or Finding(Status.OK, "Nothing is checked here.")
    return StatusTile(
        id=f"tile-{tab.slug}",
        title=tab.title,
        status=finding.status,
        reason=finding.reason,
        href=page_url(tab.slug, view.time_range),
    )


def _tab_links(tabs: Iterable[Tab], current: str, view: View) -> list[Link]:
    return [
        Link(
            title,
            page_url(slug, view.time_range),
            id=f"operations-tab-{slug or 'overview'}",
            current=slug == current,
        )
        for slug, title in [("", OVERVIEW), *((tab.slug, tab.title) for tab in tabs)]
    ]


def _range_links(slug: str, view: View) -> list[Link]:
    from apps.operations.services import TimeRange

    return [
        Link(
            _RANGE_TITLES[time_range.slug],
            page_url(slug, time_range),
            id=f"operations-range-{time_range.slug}",
            current=time_range is view.time_range,
        )
        for time_range in TimeRange
    ]


def _outside_links() -> list[Link]:
    links = (
        Link("App Platform", settings.OPERATIONS_APP_PLATFORM_URL),
        Link("Sentry", settings.OPERATIONS_SENTRY_URL),
        Link("Status page", settings.OPERATIONS_STATUS_URL),
        Link("Runbook", settings.OPERATIONS_RUNBOOK_URL),
    )
    return [link for link in links if link.href]


def _runbook_href(heading: str) -> str:
    base: str = settings.OPERATIONS_RUNBOOK_URL
    return f"{base}#{heading}" if heading and base else ""
