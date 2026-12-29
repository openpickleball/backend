"""One tag for each chart component (#805): ``{% time_chart chart %}``.

The page also includes ``charts/head.html`` in its ``extrahead`` block.
Everything a component holds is escaped by the templates, and its numbers
reach the browser through ``json_script`` only.
"""

from typing import Any

from django import template

from apps.charts.components import (
    CategoryHeatmap,
    Heatmap,
    Meter,
    NumberTile,
    RankingChart,
    StatusTile,
    TimeChart,
    Timeline,
)

register = template.Library()


def _plotted(chart: TimeChart | RankingChart | NumberTile) -> dict[str, Any]:
    return {"chart": chart, "payload": chart.payload() if chart.has_plot else None}


@register.inclusion_tag("charts/plotted.html")
def time_chart(chart: TimeChart) -> dict[str, Any]:
    return _plotted(chart)


@register.inclusion_tag("charts/plotted.html")
def ranking_chart(chart: RankingChart) -> dict[str, Any]:
    return _plotted(chart)


@register.inclusion_tag("charts/number_tile.html")
def number_tile(chart: NumberTile) -> dict[str, Any]:
    return _plotted(chart)


@register.inclusion_tag("charts/status_tile.html")
def status_tile(chart: StatusTile) -> dict[str, Any]:
    return {"chart": chart}


@register.inclusion_tag("charts/meter.html")
def meter(chart: Meter) -> dict[str, Any]:
    return {"chart": chart}


@register.inclusion_tag("charts/heatmap.html")
def heatmap(chart: Heatmap) -> dict[str, Any]:
    return {"chart": chart}


@register.inclusion_tag("charts/category_heatmap.html")
def category_heatmap(chart: CategoryHeatmap) -> dict[str, Any]:
    return {"chart": chart}


@register.inclusion_tag("charts/timeline.html")
def timeline(chart: Timeline) -> dict[str, Any]:
    return {"chart": chart}
