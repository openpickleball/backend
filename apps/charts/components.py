"""The charts and tiles of the admin's Operations pages (#805, ADR 0165).

A view builds one of these from numbers it already has, and a tag from
``templatetags/charts.py`` draws it. Nothing here reads a row, a setting,
or the clock, and nothing decides what counts as a problem: the caller
passes the status.

- Each component checks itself and raises ``ValueError`` on a mistake in
  the calling code, such as a naive time or a skipped step.
- ``payload()`` is what ``static/charts/charts.js`` draws. Its values are
  already in the unit shown, and it holds the text of every value, so a
  hover value and the table always say the same.
- ``summary``, ``headers``, and ``rows`` are the same chart as text.

``docs/charts.md`` shows how to use each one.
"""

import itertools
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Any, Protocol

NO_DATA = "No data"
NO_DATA_YET = "No data yet"
UNAVAILABLE = "unavailable"

# The stylesheet has this many series colors (--chart-series-1 onwards).
MAX_SERIES = 6
HEAT_LEVELS = 4

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)

# No double hyphen: "<id>--<part>" names a component's own elements, so two
# components can never make the same element id.
_ID = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")

# A path, a fragment, or https. No backslash, space, or control character
# anywhere: a browser reads "/\\host" and "/<tab>/host" as "//host".
_HREF = re.compile(r"(/(?!/)|#|https://)[^\\\s\x00-\x1f\x7f-\x9f]*")


class Unit(StrEnum):
    """What a number counts. Percent runs from 0 to 100.

    A component takes any string with one of these values, so a unit from
    another app's enum works, and stores this one. ``Status`` and
    ``ChartKind`` are the same.
    """

    COUNT = "count"
    SECONDS = "seconds"
    BYTES = "bytes"
    PERCENT = "percent"


class Status(StrEnum):
    OK = "ok"
    WARNING = "warning"
    PROBLEM = "problem"
    UNAVAILABLE = "unavailable"
    # Neither OK nor failing: turned off, or not used lately.
    OFF = "off"
    QUIET = "quiet"

    @property
    def word(self) -> str:
        """The text every status shows, so color is never the only sign."""
        match self:
            case Status.OK:
                return "OK"
            case Status.QUIET:
                return "No recent calls"
        return self.value.capitalize()


class ChartKind(StrEnum):
    LINE = "line"
    # Areas lie over each other. They are not added up.
    AREA = "area"
    STACKED_BARS = "bars"


class PointLike(Protocol):
    """One step of a series, from this module or another app."""

    @property
    def at(self) -> datetime: ...

    @property
    def value(self) -> float | None: ...

    @property
    def incomplete(self) -> bool: ...


# Checks


def _check_id(component_id: str) -> None:
    if not _ID.fullmatch(component_id):
        raise ValueError(
            f"The id {component_id!r} must be lowercase words joined by hyphens."
        )


def _check_text(name: str, text: str) -> None:
    if not text.strip():
        raise ValueError(f"The {name} is empty.")


def _check_time(at: datetime) -> None:
    if at.utcoffset() is None:
        raise ValueError("A time needs a time zone.")


def _check_number(value: float | None) -> None:
    if value is not None and not math.isfinite(value):
        raise ValueError("A value must be a finite number.")


def _check_points(points: Sequence[PointLike], step: timedelta) -> None:
    """Refuse a skipped time: the chart would hide the gap."""
    if step <= timedelta(0):
        raise ValueError("The step must be longer than zero.")
    for point in points:
        _check_time(point.at)
        _check_number(point.value)
    for before, after in itertools.pairwise(points):
        if after.at.astimezone(UTC) - before.at.astimezone(UTC) != step:
            raise ValueError("The points must be in order and one step apart.")


# Numbers and times as text


@dataclass(frozen=True, slots=True)
class _Display:
    """The unit a chart shows: a value is divided, then gets the suffix."""

    divisor: float
    suffix: str

    def scale(self, value: float | None) -> float | None:
        # Ten digits, to keep float noise out of the payload.
        return None if value is None else float(f"{value / self.divisor:.10g}")

    def text(self, value: float | None) -> str:
        if value is None:
            return NO_DATA
        return f"{_number_text(value / self.divisor)}{self.suffix}"


def _number_text(value: float) -> str:
    size = abs(value)
    decimals = 0 if value == int(value) or size >= 100 else 1 if size >= 10 else 2
    text = f"{value:,.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if value and text in ("0", "-0"):
        return "<0.01" if value > 0 else ">-0.01"
    return text


# (values below this, divisor, suffix). Bytes count in thousands, as KB,
# MB, and GB do.
_SECONDS = (
    (1, 0.001, " ms"),
    (120, 1, " s"),
    (7_200, 60, " min"),
    (172_800, 3_600, " h"),
    (math.inf, 86_400, " d"),
)
_BYTES = (
    (1e3, 1, " B"),
    (1e6, 1e3, " KB"),
    (1e9, 1e6, " MB"),
    (1e12, 1e9, " GB"),
    (math.inf, 1e12, " TB"),
)


def _display(unit: str, values: Iterable[float | None]) -> _Display:
    """The one unit that suits the largest of ``values``."""
    unit = Unit(unit)
    if unit is Unit.COUNT:
        return _Display(1, "")
    if unit is Unit.PERCENT:
        return _Display(1, "%")
    largest = max((abs(value) for value in values if value is not None), default=0)
    if unit is Unit.SECONDS and not largest:
        return _Display(1, " s")
    scale = _SECONDS if unit is Unit.SECONDS else _BYTES
    return next(
        _Display(divisor, suffix) for below, divisor, suffix in scale if largest < below
    )


def value_text(unit: str, value: float) -> str:
    """One number as the charts write it, such as "12.5 s"."""
    return _display(unit, [value]).text(value)


def _milliseconds(at: datetime) -> int:
    return round(at.timestamp() * 1000)


def _time_text(at: datetime) -> str:
    return f"{at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _time_texts(points: Sequence[PointLike], step: timedelta) -> list[str]:
    """Each time in UTC, as a date alone when every point is one UTC day."""
    times = [point.at.astimezone(UTC) for point in points]
    if step % DAY == timedelta(0) and all(at.time() == time(0) for at in times):
        return [f"{at:%Y-%m-%d}" for at in times]
    return [_time_text(at) for at in times]


def _counted(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


# Series


@dataclass(frozen=True, slots=True)
class Point:
    """One step of a series. A ``value`` of None is a gap, never zero."""

    at: datetime
    value: float | None
    incomplete: bool = False

    def __post_init__(self) -> None:
        _check_time(self.at)
        _check_number(self.value)


@dataclass(frozen=True, slots=True)
class ChartSeries:
    label: str
    points: Sequence[PointLike]

    def __post_init__(self) -> None:
        _check_text("series label", self.label)
        object.__setattr__(self, "points", tuple(self.points))


def _same_times(series: ChartSeries, longest: ChartSeries) -> ChartSeries:
    """``series`` with every time of ``longest``.

    It may lack the newest one alone: ``read_series`` leaves out a step
    that is still being filled, for each series on its own. That step has
    no data yet.
    """
    times = [point.at for point in longest.points]
    own = [point.at for point in series.points]
    if own == times:
        return series
    if own != times[:-1]:
        raise ValueError("Every series needs the same times.")
    return ChartSeries(series.label, (*series.points, Point(times[-1], None)))


@dataclass(frozen=True, slots=True)
class Row:
    """One row of a "Show as table" view."""

    head: str
    cells: tuple[str, ...]


def _has_values(points: Iterable[PointLike]) -> bool:
    return any(point.value is not None for point in points)


def _point_text(point: PointLike, display: _Display) -> str:
    text = display.text(point.value)
    return f"{text} (incomplete)" if point.incomplete else text


def _series_payload(series: ChartSeries, display: _Display) -> dict[str, Any]:
    return {
        "label": series.label,
        "values": [display.scale(point.value) for point in series.points],
        "texts": [_point_text(point, display) for point in series.points],
        "incomplete": [point.incomplete for point in series.points],
    }


def _series_summary(series: ChartSeries, times: list[str], display: _Display) -> str:
    known = [
        (point.value, at)
        for point, at in zip(series.points, times, strict=True)
        if point.value is not None
    ]
    if not known:
        return f"{series.label}: no data."
    latest, at = known[-1]
    values = [value for value, _ in known]
    parts = [
        f"{series.label}: latest {display.text(latest)} at {at}.",
        f"Lowest {display.text(min(values))}, highest {display.text(max(values))}.",
    ]
    if gaps := len(series.points) - len(known):
        parts.append(
            f"{_counted(gaps, 'point has', 'points have')} no data.",
        )
    if incomplete := sum(point.incomplete for point in series.points):
        parts.append(f"{_counted(incomplete, 'point is', 'points are')} incomplete.")
    return " ".join(parts)


def _series_rows(
    all_series: Sequence[ChartSeries], times: list[str], display: _Display
) -> tuple[Row, ...]:
    """A row for each time, newest first."""
    columns = [
        [_point_text(point, display) for point in series.points]
        for series in all_series
    ]
    return tuple(
        Row(at, tuple(column[index] for column in columns))
        for index, at in reversed(list(enumerate(times)))
    )


# Charts drawn by Chart.js


@dataclass(frozen=True, slots=True)
class Threshold:
    """A dashed line across the chart, such as a limit."""

    value: float
    label: str

    def __post_init__(self) -> None:
        _check_number(self.value)
        _check_text("threshold label", self.label)


@dataclass(frozen=True, slots=True)
class Marker:
    """A line at one time, such as a deploy."""

    at: datetime
    label: str

    def __post_init__(self) -> None:
        _check_time(self.at)
        _check_text("marker label", self.label)


@dataclass(frozen=True, slots=True)
class TimeChart:
    """Lines, areas, or stacked bars over time.

    Every series has the same times, exactly ``step`` apart, with a gap as
    a point without a value. A series may lack only the newest time.
    """

    id: str
    title: str
    kind: str
    unit: str
    y_label: str
    step: timedelta
    series: Sequence[ChartSeries]
    threshold: Threshold | None = None
    markers: Sequence[Marker] = ()
    available: bool = True

    def __post_init__(self) -> None:
        _check_id(self.id)
        _check_text("title", self.title)
        object.__setattr__(self, "unit", Unit(self.unit))
        object.__setattr__(self, "kind", ChartKind(self.kind))
        _check_text("axis label", self.y_label)
        object.__setattr__(self, "series", tuple(self.series))
        if not 1 <= len(self.series) <= MAX_SERIES:
            raise ValueError(f"A chart has 1 to {MAX_SERIES} series.")
        if len({series.label for series in self.series}) != len(self.series):
            raise ValueError("Each series needs a label of its own.")
        for series in self.series:
            _check_points(series.points, self.step)
        longest = max(self.series, key=lambda series: len(series.points))
        object.__setattr__(
            self, "series", tuple(_same_times(one, longest) for one in self.series)
        )
        times = [point.at for point in longest.points]
        # A marker in the newest step counts, one outside the chart does not.
        markers = [
            marker
            for marker in self.markers
            if times and times[0] <= marker.at <= times[-1] + self.step
        ]
        object.__setattr__(
            self, "markers", tuple(sorted(markers, key=lambda marker: marker.at))
        )

    @property
    def message(self) -> str:
        """What shows instead of the chart, or an empty string."""
        if not self.available:
            return UNAVAILABLE
        if not any(_has_values(series.points) for series in self.series):
            return NO_DATA_YET
        return ""

    @property
    def has_plot(self) -> bool:
        return not self.message

    @property
    def _display(self) -> _Display:
        values = [point.value for series in self.series for point in series.points]
        if self.threshold is not None:
            values.append(self.threshold.value)
        return _display(self.unit, values)

    @property
    def _times(self) -> list[str]:
        return _time_texts(self.series[0].points, self.step)

    def payload(self) -> dict[str, Any]:
        display = self._display
        return {
            "kind": str(self.kind),
            "yLabel": self.y_label,
            "suffix": display.suffix,
            "step": round(self.step.total_seconds() * 1000),
            "times": [_milliseconds(point.at) for point in self.series[0].points],
            "timeTexts": self._times,
            "series": [_series_payload(series, display) for series in self.series],
            "threshold": None
            if self.threshold is None
            else {
                "value": display.scale(self.threshold.value),
                "label": f"{self.threshold.label}: "
                f"{display.text(self.threshold.value)}",
            },
            "markers": [
                {"at": _milliseconds(marker.at), "label": marker.label}
                for marker in self.markers
            ],
        }

    @property
    def summary(self) -> tuple[str, ...]:
        display, times = self._display, self._times
        lines = [_series_summary(series, times, display) for series in self.series]
        if self.threshold is not None:
            lines.append(
                f"{self.threshold.label}: {display.text(self.threshold.value)}."
            )
        lines += [
            f"{marker.label}: {_time_text(marker.at)}." for marker in self.markers
        ]
        return tuple(lines)

    @property
    def headers(self) -> tuple[str, ...]:
        return ("Time (UTC)", *(series.label for series in self.series))

    @property
    def rows(self) -> tuple[Row, ...]:
        return _series_rows(self.series, self._times, self._display)


@dataclass(frozen=True, slots=True)
class RankingRow:
    label: str
    value: float

    def __post_init__(self) -> None:
        _check_text("row label", self.label)
        _check_number(self.value)


@dataclass(frozen=True, slots=True)
class RankingChart:
    """Horizontal bars, highest first."""

    id: str
    title: str
    unit: str
    x_label: str
    ranked: Sequence[RankingRow]
    available: bool = True

    def __post_init__(self) -> None:
        _check_id(self.id)
        _check_text("title", self.title)
        object.__setattr__(self, "unit", Unit(self.unit))
        _check_text("axis label", self.x_label)
        ranked = sorted(self.ranked, key=lambda row: row.value, reverse=True)
        object.__setattr__(self, "ranked", tuple(ranked))

    @property
    def message(self) -> str:
        """What shows instead of the chart, or an empty string."""
        if not self.available:
            return UNAVAILABLE
        return "" if self.ranked else NO_DATA_YET

    @property
    def has_plot(self) -> bool:
        return not self.message

    @property
    def _display(self) -> _Display:
        return _display(self.unit, [row.value for row in self.ranked])

    def payload(self) -> dict[str, Any]:
        display = self._display
        return {
            "kind": "ranking",
            "xLabel": self.x_label,
            "suffix": display.suffix,
            "labels": [row.label for row in self.ranked],
            "values": [display.scale(row.value) for row in self.ranked],
            "texts": [display.text(row.value) for row in self.ranked],
        }

    @property
    def summary(self) -> tuple[str, ...]:
        if not self.ranked:
            return ()
        display = self._display
        first, last = self.ranked[0], self.ranked[-1]
        return (
            f"{_counted(len(self.ranked), 'row', 'rows')}. "
            f"Highest: {first.label}, {display.text(first.value)}. "
            f"Lowest: {last.label}, {display.text(last.value)}.",
        )

    @property
    def headers(self) -> tuple[str, ...]:
        return ("Name", self.x_label)

    @property
    def rows(self) -> tuple[Row, ...]:
        display = self._display
        return tuple(Row(row.label, (display.text(row.value),)) for row in self.ranked)


@dataclass(frozen=True, slots=True)
class NumberTile:
    """A number, its change from the period before, and maybe a sparkline.

    ``previous_label`` names that period, such as "the 24 hours before".
    """

    id: str
    title: str
    unit: str
    value: float | None
    previous: float | None
    previous_label: str
    points: Sequence[PointLike] = ()
    step: timedelta | None = None
    available: bool = True

    def __post_init__(self) -> None:
        _check_id(self.id)
        _check_text("title", self.title)
        object.__setattr__(self, "unit", Unit(self.unit))
        _check_text("previous label", self.previous_label)
        _check_number(self.value)
        _check_number(self.previous)
        object.__setattr__(self, "points", tuple(self.points))
        if self.points:
            if self.step is None:
                raise ValueError("A sparkline needs the step of its points.")
            _check_points(self.points, self.step)

    @property
    def message(self) -> str:
        """What shows instead of the number, or an empty string."""
        if not self.available:
            return UNAVAILABLE
        return NO_DATA_YET if self.value is None else ""

    @property
    def has_plot(self) -> bool:
        return not self.message and _has_values(self.points)

    @property
    def value_text(self) -> str:
        return _display(self.unit, [self.value]).text(self.value)

    @property
    def change_text(self) -> str:
        """The change in words, so no color or arrow has to carry it."""
        if self.value is None or self.previous is None:
            return f"Nothing to compare with in {self.previous_label}"
        before = _display(self.unit, [self.previous]).text(self.previous)
        since = f"from {before} in {self.previous_label}"
        change = self.value - self.previous
        # Float noise is no change: both numbers read the same.
        if self.value_text == before:
            return f"No change {since}"
        direction = "Up" if change > 0 else "Down"
        if self.unit is Unit.PERCENT:
            size = _number_text(abs(change))
            return f"{direction} {size} {'point' if size == '1' else 'points'} {since}"
        if not self.previous:
            return f"{direction} {since}"
        share = round(abs(change / self.previous) * 100)
        return f"{direction} {f'{share:,}%' if share else 'less than 1%'} {since}"

    @property
    def _series(self) -> ChartSeries:
        return ChartSeries(self.title, self.points)

    @property
    def _display(self) -> _Display:
        return _display(self.unit, [point.value for point in self.points])

    @property
    def _times(self) -> list[str]:
        return _time_texts(self.points, self.step or HOUR)

    def payload(self) -> dict[str, Any]:
        display = self._display
        return {
            "kind": "sparkline",
            "suffix": display.suffix,
            "times": [_milliseconds(point.at) for point in self.points],
            "timeTexts": self._times,
            "series": [_series_payload(self._series, display)],
        }

    @property
    def summary(self) -> tuple[str, ...]:
        return (_series_summary(self._series, self._times, self._display),)

    @property
    def headers(self) -> tuple[str, ...]:
        return ("Time (UTC)", self.title)

    @property
    def rows(self) -> tuple[Row, ...]:
        return _series_rows([self._series], self._times, self._display)


# Tiles and charts drawn by the templates alone


@dataclass(frozen=True, slots=True)
class StatusTile:
    id: str
    title: str
    status: str
    reason: str
    href: str | None = None

    def __post_init__(self) -> None:
        _check_id(self.id)
        _check_text("title", self.title)
        object.__setattr__(self, "status", Status(self.status))
        if self.href is not None and not _HREF.fullmatch(self.href):
            raise ValueError("The href must be a path, a fragment, or https.")


@dataclass(frozen=True, slots=True)
class Meter:
    """A value against its limit. The caller decides the status."""

    id: str
    title: str
    unit: str
    value: float | None
    limit: float
    status: str
    available: bool = True

    def __post_init__(self) -> None:
        _check_id(self.id)
        _check_text("title", self.title)
        object.__setattr__(self, "unit", Unit(self.unit))
        object.__setattr__(self, "status", Status(self.status))
        _check_number(self.value)
        _check_number(self.limit)
        if self.limit <= 0:
            raise ValueError("The limit must be more than zero.")

    @property
    def message(self) -> str:
        """What shows instead of the meter, or an empty string."""
        if not self.available:
            return UNAVAILABLE
        return NO_DATA_YET if self.value is None else ""

    @property
    def _percent(self) -> float:
        return (self.value or 0) / self.limit * 100

    @property
    def text(self) -> str:
        display = _display(self.unit, [self.value, self.limit])
        return (
            f"{_number_text(self._percent)}% used: "
            f"{display.text(self.value)} of {display.text(self.limit)}"
        )

    @property
    def bar_width(self) -> str:
        """The width attribute of the bar, never past its end."""
        return f"{min(max(self._percent, 0), 100):.4g}%"


@dataclass(frozen=True, slots=True)
class HeatCell:
    """One hour or day. ``level`` is 1 to 4, or zero, gap, or outside."""

    level: str
    text: str = ""
    title: str = ""


@dataclass(frozen=True, slots=True)
class HeatLine:
    """One row: a day, or a name."""

    text: str
    cells: tuple[HeatCell, ...]


def _highest(points: Iterable[PointLike]) -> float:
    return max((abs(point.value or 0) for point in points), default=0)


def _heat_cell(
    point: PointLike, highest: float, display: _Display, where: str
) -> HeatCell:
    """The cell of a point, on the scale from zero to ``highest``."""
    text = _point_text(point, display)
    if point.value is None:
        level = "gap"
    elif not point.value:
        level = "zero"
    else:
        level = str(math.ceil(abs(point.value) / highest * HEAT_LEVELS))
    return HeatCell(level, text, f"{where}: {text}")


def _heat_legend(
    unit: str, points: Sequence[PointLike], display: _Display
) -> tuple[HeatCell, ...]:
    """The key: what each level means, from no data to the highest.

    When every value is a whole number, so is every limit, and a level that
    holds none is left out: up to 0.75 failures says nothing.
    """
    highest = _highest(points)
    limits = [highest * level / HEAT_LEVELS for level in range(HEAT_LEVELS + 1)]
    if unit == Unit.COUNT and all(float(p.value or 0).is_integer() for p in points):
        limits = [math.floor(limit) for limit in limits]
    return (
        HeatCell("gap", NO_DATA),
        HeatCell("zero", display.text(0)),
        *(
            HeatCell(str(level), f"up to {display.text(limit)}")
            for level, (below, limit) in enumerate(itertools.pairwise(limits), start=1)
            if limit > below
        ),
    )


@dataclass(frozen=True, slots=True)
class Heatmap:
    """Hourly points: a row for each UTC day, a column for each hour."""

    id: str
    title: str
    unit: str
    points: Sequence[PointLike]
    available: bool = True
    days: tuple[HeatLine, ...] = field(init=False)

    def __post_init__(self) -> None:
        _check_id(self.id)
        _check_text("title", self.title)
        object.__setattr__(self, "unit", Unit(self.unit))
        object.__setattr__(self, "points", tuple(self.points))
        _check_points(self.points, HOUR)
        if any(
            point.at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
            != point.at
            for point in self.points
        ):
            raise ValueError("Each point of a heatmap must start on the hour.")
        object.__setattr__(self, "days", self._build_days())

    def _build_days(self) -> tuple[HeatLine, ...]:
        display = self._display
        highest = _highest(self.points)
        days: dict[date, list[HeatCell]] = {}
        for point in self.points:
            at = point.at.astimezone(UTC)
            cells = days.setdefault(at.date(), [HeatCell("outside")] * 24)
            cells[at.hour] = _heat_cell(point, highest, display, _time_text(at))
        return tuple(
            HeatLine(day.isoformat(), tuple(cells)) for day, cells in days.items()
        )

    @property
    def message(self) -> str:
        """What shows instead of the heatmap, or an empty string."""
        if not self.available:
            return UNAVAILABLE
        return "" if _has_values(self.points) else NO_DATA_YET

    @property
    def _display(self) -> _Display:
        return _display(self.unit, [point.value for point in self.points])

    @property
    def legend(self) -> tuple[HeatCell, ...]:
        return _heat_legend(self.unit, self.points, self._display)

    @property
    def hours(self) -> tuple[str, ...]:
        return tuple(f"{hour:02}" for hour in range(24))

    @property
    def summary(self) -> tuple[str, ...]:
        known = [
            (point.value, _time_text(point.at))
            for point in self.points
            if point.value is not None
        ]
        if not known:
            return ()
        display = self._display
        highest = max(known, key=lambda pair: pair[0])
        lowest = min(known, key=lambda pair: pair[0])
        parts = [
            f"Highest {display.text(highest[0])} at {highest[1]}.",
            f"Lowest {display.text(lowest[0])} at {lowest[1]}.",
        ]
        if gaps := len(self.points) - len(known):
            parts.append(f"{_counted(gaps, 'hour has', 'hours have')} no data.")
        if incomplete := sum(point.incomplete for point in self.points):
            parts.append(f"{_counted(incomplete, 'hour is', 'hours are')} incomplete.")
        return (" ".join(parts),)

    @property
    def headers(self) -> tuple[str, ...]:
        return ("Day (UTC)", *(f"{hour}:00" for hour in self.hours))

    @property
    def rows(self) -> tuple[Row, ...]:
        return tuple(
            Row(day.text, tuple(cell.text for cell in day.cells))
            for day in reversed(self.days)
        )


@dataclass(frozen=True, slots=True)
class CategoryHeatmap:
    """Daily points of several series: a row for each, a column for each day.

    Every series has the same UTC days, and all rows share one scale. The
    caller picks which rows to show and in which order. ``name_label`` says
    what a row is, such as "Task".
    """

    id: str
    title: str
    unit: str
    name_label: str
    series: Sequence[ChartSeries]
    available: bool = True

    def __post_init__(self) -> None:
        _check_id(self.id)
        _check_text("title", self.title)
        _check_text("name label", self.name_label)
        object.__setattr__(self, "unit", Unit(self.unit))
        object.__setattr__(self, "series", tuple(self.series))
        if len({series.label for series in self.series}) != len(self.series):
            raise ValueError("Each series needs a label of its own.")
        for series in self.series:
            _check_points(series.points, DAY)
            if [point.at for point in series.points] != self._times:
                raise ValueError("Every series needs the same times.")
        if any(at.astimezone(UTC).time() != time(0) for at in self._times):
            raise ValueError("Each point must be at midnight in UTC.")

    @property
    def _times(self) -> list[datetime]:
        return [point.at for point in self.series[0].points] if self.series else []

    @property
    def _points(self) -> list[PointLike]:
        return [point for series in self.series for point in series.points]

    @property
    def _dates(self) -> list[str]:
        return [f"{at.astimezone(UTC):%Y-%m-%d}" for at in self._times]

    @property
    def _display(self) -> _Display:
        return _display(self.unit, [point.value for point in self._points])

    @property
    def message(self) -> str:
        """What shows instead of the heatmap, or an empty string."""
        if not self.available:
            return UNAVAILABLE
        return "" if _has_values(self._points) else NO_DATA_YET

    @property
    def days(self) -> tuple[str, ...]:
        """The month and day of each column."""
        return tuple(day[5:] for day in self._dates)

    @property
    def lines(self) -> tuple[HeatLine, ...]:
        display, highest, dates = self._display, _highest(self._points), self._dates
        return tuple(
            HeatLine(
                series.label,
                tuple(
                    _heat_cell(point, highest, display, f"{series.label}, {day}")
                    for point, day in zip(series.points, dates, strict=True)
                ),
            )
            for series in self.series
        )

    @property
    def legend(self) -> tuple[HeatCell, ...]:
        return _heat_legend(self.unit, self._points, self._display)

    @property
    def summary(self) -> tuple[str, ...]:
        """The highest day, what each row adds up to, and the gaps."""
        known = [
            (point.value, series.label, day)
            for series in self.series
            for point, day in zip(series.points, self._dates, strict=True)
            if point.value is not None
        ]
        if not known:
            return ()
        display = self._display
        value, label, day = max(known, key=lambda cell: cell[0])
        gaps = sum(
            all(point.value is None for point in column)
            for column in zip(*(series.points for series in self.series), strict=True)
        )
        totals = [
            (series.label, sum(point.value or 0 for point in series.points))
            for series in self.series
        ]
        return (
            f"Highest {display.text(value)}: {label}, {day}.",
            *(f"{name}: {display.text(total)} in all." for name, total in totals),
            *([f"{_counted(gaps, 'day has', 'days have')} no data."] if gaps else []),
        )

    @property
    def headers(self) -> tuple[str, ...]:
        return (self.name_label, *self._dates)

    @property
    def rows(self) -> tuple[Row, ...]:
        return tuple(
            Row(line.text, tuple(cell.text for cell in line.cells))
            for line in self.lines
        )


@dataclass(frozen=True, slots=True)
class TimelineEvent:
    at: datetime
    text: str
    # A short word for the kind of event, such as "Release".
    kind: str = ""
    # Only the UTC day is known, so no time shows.
    whole_day: bool = False

    def __post_init__(self) -> None:
        _check_time(self.at)
        _check_text("event text", self.text)

    @property
    def _day(self) -> str:
        return self.at.astimezone(UTC).date().isoformat()

    @property
    def time_text(self) -> str:
        return self._day if self.whole_day else _time_text(self.at)

    @property
    def machine_time(self) -> str:
        return self._day if self.whole_day else self.at.astimezone(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class Timeline:
    """Events, newest first."""

    id: str
    title: str
    events: Sequence[TimelineEvent]
    available: bool = True

    def __post_init__(self) -> None:
        _check_id(self.id)
        _check_text("title", self.title)
        events = sorted(self.events, key=lambda event: event.at, reverse=True)
        object.__setattr__(self, "events", tuple(events))

    @property
    def message(self) -> str:
        """What shows instead of the events, or an empty string."""
        if not self.available:
            return UNAVAILABLE
        return "" if self.events else NO_DATA_YET
