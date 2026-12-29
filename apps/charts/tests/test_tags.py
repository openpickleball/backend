"""The chart tags: escaped, unique ids, text for every chart, no inline code."""

import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from typing import Any

import pytest
from django.template import Context, Template

from apps.charts.components import (
    CategoryHeatmap,
    ChartKind,
    ChartSeries,
    Heatmap,
    Marker,
    Meter,
    NumberTile,
    Point,
    RankingChart,
    RankingRow,
    Status,
    StatusTile,
    Threshold,
    TimeChart,
    Timeline,
    TimelineEvent,
    Unit,
)

START = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
MIDNIGHT = datetime(2026, 12, 1, tzinfo=UTC)
EVIL = "</script><img src=x onerror=alert(1)>\"'&<!--"


def points(*values: float | None) -> tuple[Point, ...]:
    return tuple(Point(START + n * HOUR, value) for n, value in enumerate(values))


def every_component(text: str = "Some text", **fields: Any) -> dict[str, Any]:
    """One of each component, with ``text`` in every field that takes text."""
    available = {"available": fields.get("available", True)}
    return {
        "time_chart": TimeChart(
            "time",
            text,
            ChartKind.LINE,
            Unit.COUNT,
            text,
            HOUR,
            [ChartSeries(text, points(1, None, 3)), ChartSeries("b", points(1, 2, 3))],
            threshold=Threshold(2, text),
            markers=[Marker(START, text)],
            **available,
        ),
        "ranking_chart": RankingChart(
            "ranking", text, Unit.COUNT, text, [RankingRow(text, 2)], **available
        ),
        "number_tile": NumberTile(
            "number", text, Unit.COUNT, 3, 2, text, points(1, 3), HOUR, **available
        ),
        "status_tile": StatusTile(
            "status",
            text,
            Status.WARNING,
            text,
            href=f"/a?b={text.replace(chr(32), chr(47))}",
        ),
        "meter": Meter("meter", text, Unit.COUNT, 3, 10, Status.OK, **available),
        "heatmap": Heatmap(
            "heatmap", text, Unit.COUNT, points(1, None, 3), **available
        ),
        "category_heatmap": CategoryHeatmap(
            "category-heatmap",
            text,
            Unit.COUNT,
            text,
            [ChartSeries(text, (Point(MIDNIGHT, 1), Point(MIDNIGHT + 24 * HOUR, 3)))],
            **available,
        ),
        "timeline": Timeline(
            "timeline", text, [TimelineEvent(START, text, text)], **available
        ),
    }


TAGS = tuple(every_component())
CANVAS_TAGS = ("time_chart", "ranking_chart", "number_tile")
TABLE_TAGS = (*CANVAS_TAGS, "heatmap", "category_heatmap")


def render(tag: str, component: Any) -> str:
    template = Template(f"{{% load charts %}}{{% {tag} component %}}")
    return template.render(Context({"component": component}))


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.seen.append((tag, dict(attrs)))


def elements(html: str) -> list[tuple[str, dict[str, str | None]]]:
    parser = _Tags()
    parser.feed(html)
    return parser.seen


def json_block(html: str) -> str:
    match = re.search(
        r'<script id="[^"]+" type="application/json">(.*?)</script>', html, re.DOTALL
    )
    assert match is not None
    return match.group(1)


@pytest.mark.parametrize("tag", TAGS)
def test_markup_in_a_label_stays_text(tag: str) -> None:
    html = render(tag, every_component(EVIL)[tag])
    names = {name for name, _ in elements(html)}
    assert "img" not in names
    assert "<!--" not in html
    assert "<img" not in html
    assert html.count("</script>") == html.count("<script")
    assert EVIL in unescape(html)


@pytest.mark.parametrize("tag", CANVAS_TAGS)
def test_markup_in_the_json_block_is_escaped_and_kept(tag: str) -> None:
    component = every_component(EVIL)[tag]
    block = json_block(render(tag, component))
    assert not set("<>&") & set(block)
    assert json.loads(block) == component.payload()


def test_every_element_id_is_unique_and_belongs_to_its_component() -> None:
    components = every_component()
    html = "".join(render(tag, component) for tag, component in components.items())
    ids = [attrs["id"] for _, attrs in elements(html) if "id" in attrs]
    assert [name for name, count in Counter(ids).items() if count > 1] == []
    own = {component.id for component in components.values()}
    assert {str(name).split("--")[0] for name in ids} == own


@pytest.mark.parametrize("tag", TAGS)
def test_no_inline_style_script_or_handler(tag: str) -> None:
    for name, attrs in elements(render(tag, every_component()[tag])):
        assert name != "style"
        assert name != "script" or attrs["type"] == "application/json"
        assert "style" not in attrs
        assert not [attr for attr in attrs if attr.startswith("on")]


@pytest.mark.parametrize("tag", TAGS)
def test_a_component_is_a_group_named_by_its_title(tag: str) -> None:
    component = every_component("Its title")[tag]
    seen = elements(render(tag, component))
    assert seen[0][1]["role"] == "group"
    assert seen[0][1]["aria-labelledby"] == f"{component.id}--title"
    assert ("h3", {"id": f"{component.id}--title", "class": "chart-title"}) in seen


@pytest.mark.parametrize("tag", TABLE_TAGS)
def test_every_chart_has_a_summary_and_a_table(tag: str) -> None:
    component = every_component()[tag]
    html = render(tag, component)
    for line in component.summary:
        assert line in unescape(html)
    names = [name for name, _ in elements(html)]
    assert names.count("details") == names.count("caption") == 1
    heads = [attrs for name, attrs in elements(html) if name == "th"]
    assert [attrs["scope"] for attrs in heads] == [
        *["col"] * len(component.headers),
        *["row"] * len(component.rows),
    ]
    # The table scrolls, so the keyboard must reach it.
    scroller = next(
        attrs for _, attrs in elements(html) if attrs.get("class") == "chart-scroll"
    )
    assert scroller["tabindex"] == "0"
    assert scroller["role"] == "region"
    assert scroller["aria-label"]


@pytest.mark.parametrize("tag", CANVAS_TAGS)
def test_without_javascript_there_is_no_empty_box(tag: str) -> None:
    seen = elements(render(tag, every_component()[tag]))
    box = next(attrs for _, attrs in seen if "data-chart-plot" in attrs)
    assert "hidden" in box
    canvas = next(attrs for name, attrs in seen if name == "canvas")
    assert canvas["aria-hidden"] == "true"


@pytest.mark.parametrize("tag", CANVAS_TAGS)
def test_the_canvas_and_its_box_have_no_id(tag: str) -> None:
    """HTMX copies the attributes of an element whose id it knows onto the new
    one, and Chart.js gives the canvas a style: the policy would refuse it."""
    seen = elements(render(tag, every_component()[tag]))
    for name, attrs in seen:
        if name == "canvas" or "data-chart-plot" in attrs:
            assert "id" not in attrs


@pytest.mark.parametrize("tag", [tag for tag in TAGS if tag != "status_tile"])
def test_an_unavailable_component_says_so_and_draws_nothing(tag: str) -> None:
    html = render(tag, every_component(available=False)[tag])
    assert ">unavailable<" in html
    names = {name for name, _ in elements(html)}
    assert not names & {"canvas", "script", "details", "svg", "ol"}


def test_an_empty_chart_says_no_data_yet() -> None:
    empty = RankingChart("ranking", "Ranking", Unit.COUNT, "Tasks", [])
    assert ">No data yet<" in render("ranking_chart", empty)


@pytest.mark.parametrize("status", Status)
def test_a_status_shows_its_word(status: Status) -> None:
    tile = render("status_tile", StatusTile("s", "Worker", status, "A reason"))
    assert f">{status.word}<" in tile
    assert "A reason" in tile
    assert "<a " not in tile
    meter = render("meter", Meter("m", "Disk", Unit.COUNT, 1, 2, status))
    assert f">{status.word}<" in meter


def test_a_meter_draws_its_share() -> None:
    html = render("meter", every_component()["meter"])
    assert 'width="30%"' in html
    assert "30% used: 3 of 10" in html


def test_a_number_without_points_has_no_plot() -> None:
    html = render(
        "number_tile", NumberTile("n", "N", Unit.COUNT, 3, 2, "the day before")
    )
    assert "Up 50% from 2 in the day before" in html
    assert "canvas" not in html
    assert "<details" not in html
