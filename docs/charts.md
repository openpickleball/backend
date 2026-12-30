# Charts in the admin

The Operations pages draw their charts and tiles with the components in `apps/charts` (#805, ADR 0165). Chart.js draws lines, areas, bars, rankings, and sparklines. Django templates draw the rest. The app has no models, and it reads no row, no setting, and no clock.

To see every component, turn `DJANGO_DEBUG` on, sign in to the admin, and open `operations/charts/` under the admin's address. The page shows made-up data. With DEBUG off it answers 404.

## Use a component

Build it in the view:

```python
from datetime import timedelta

from apps.charts.components import (
    ChartKind, ChartSeries, Marker, Threshold, TimeChart, Unit,
)

waiting = TimeChart(
    id="tasks-waiting",
    title="Tasks waiting, 24 hours",
    kind=ChartKind.LINE,
    unit=Unit.COUNT,
    y_label="Tasks",
    step=timedelta(minutes=5),
    series=[ChartSeries("email", email_points), ChartSeries("ratings", rating_points)],
    threshold=Threshold(100, "Limit"),
    markers=[Marker(deployed_at, "Deploy v1.4.0")],
)
```

Draw it in the template. Include `charts/head.html` on pages that show charts, or that a swap can bring charts to, and on no other page.

```html
{% load charts %}
{% block extrahead %}{{ block.super }}{% include "charts/head.html" %}{% endblock %}
{% block content %}{% time_chart waiting %}{% endblock %}
```

| Tag | Component | Shows |
| --- | --- | --- |
| `time_chart` | `TimeChart` | Lines, areas that lie over each other, or stacked bars, for 1 to 6 series |
| `ranking_chart` | `RankingChart` with `RankingRow` | Horizontal bars, highest first |
| `number_tile` | `NumberTile` | A number, its change from the period before, and a sparkline when it has points |
| `status_tile` | `StatusTile` | OK, Warning, Problem, Unavailable, Off, or No recent calls, with a reason and an optional link |
| `meter` | `Meter` | A value against its limit, such as disk used |
| `heatmap` | `Heatmap` | Hourly points, with a row for each UTC day |
| `category_heatmap` | `CategoryHeatmap` with `ChartSeries` | Daily points of several series: a row for each, a column for each UTC day |
| `timeline` | `Timeline` with `TimelineEvent` | Events, newest first. `whole_day=True` shows the date alone, for an event whose time is not known or must not show |

Put tiles in a `<div class="chart-tiles">` to lay them side by side.

### Draw stored samples

`read_series` in `apps/operations/services.py` returns what a chart needs. Pass its points, its `step`, and the unit of its metric as they are:

```python
found = read_series(["queue_length"], TimeRange.DAY)["queue_length"]
queues = TimeChart(
    id="queue-length",
    title="Tasks waiting, 24 hours",
    kind=ChartKind.LINE,
    unit=found[0].metric.unit,
    y_label="Tasks",
    step=found[0].step,
    series=[ChartSeries(one.label or "all queues", one.points) for one in found],
)
```

A metric without labels has one series with the label `""`. Give it a label of your own, because an empty one is refused. `read_series` leaves out the step still being filled while a series has nothing in it, so one series can be a step shorter than the others. The chart shows no data there.

Rules that hold for all of them:

- A point has a time (`at`), a `value`, and `incomplete`. Any object with these three works, so the points of another app need no copy. A `value` of None is a gap, never zero.
- Every series of a chart has the same times, exactly one `step` apart. Only the newest step may be missing. Any other skipped time raises `ValueError`, because it would hide a gap.
- Times need a time zone. Pages show them in UTC.
- Values are plain: counts, seconds, bytes, or percent from 0 to 100. The chart picks one unit that suits its largest value, such as ms or GB. Bytes count in thousands, so 1 GB is 1,000,000,000 bytes.
- `available=False` shows "unavailable". A chart without a value shows "No data yet".
- The caller decides the status of a tile or meter. No limit is set here.
- The link of a status tile is a path, a fragment, or https, with no backslash, space, or control character.
- A `CategoryHeatmap` has one scale for all its rows, and shows every row it gets, in the same order. The caller picks them: about 10 to 30 names and 30 days read well.
- The key of a heatmap of counts (`Unit.COUNT`) that are all whole numbers has whole numbers, and leaves out a level that no whole number falls in.
- A very small part of a stacked bar may be too thin to see. Give failures that matter a chart of their own.
- A bar is centered on the start of its step, and a marker such as a deploy is drawn in the space of its step, which can be wider than the bar. The summary has its exact time. `docs/operations-dashboard.md` says how to get the releases.
- An id is lowercase words joined by single hyphens, and is used once on a page. The parts of a component use `<id>--<part>`.

Each chart has a summary and a "Show as table" view with the same text as its hover values. The canvas is hidden from screen readers. Without JavaScript the summaries, tables, tiles, and heatmaps still work.

## Refresh and swap

`static/charts/charts.js` sets `window.OpenCharts` with two functions.

- **Refresh:** `OpenCharts.refresh(target, html)` gives the panel `target` new values from `html`, the new content of that panel. It keeps every element whose tag and id match, so an open hover value, an open table, the scroll position, and the keyboard focus stay. It changes only what differs. Use it for a timed refresh of the same tab and range. A refresh that changes the order of panels has to move some of them, and an open table that moved scrolls back to its start.
- **Never pass a login page to `refresh()`.** When the admin session has ended, a page answers with one, unless it answers a refresh with 403 as the Operations pages do. Check the answer first (its status, whether it was redirected, and that the panel is in it), and stop refreshing when it is not the panel.
- **Swap:** put new elements in the page in any way, such as HTMX does. The script sees the change by itself. It destroys each chart that left the page and draws each new one. Nothing has to be called.
- **HTMX after a refresh:** HTMX does not see what `refresh()` changes, so call `htmx.process(target)` after it. Tested with HTMX 2.0.11: without the call, a new link inside an `hx-boost` element loads a full page, and a link whose address changed still opens the old address. With the call, both work. A normal HTMX swap needs no call.
- `OpenCharts.sync()` does that same check by hand. Call it after changing the text of a chart's JSON block without changing any element.

For a good refresh, give an id to any element that can come, go, or move. Elements without an id are matched by their order, their class, and the ids inside them. Do not give the canvas or its box an id. HTMX copies attributes between an old and a new element with the same id, and the policy would refuse the style that Chart.js gives the canvas.

The Content Security Policy (ADR 0040) allows no inline script, no inline style, and no eval. The components need none of them, so do not add any.

## Colors

`static/charts/charts.css` holds the colors for light and dark, with the same three selectors as Django's `dark_mode.css`. `test_stylesheet.py` checks their contrast: 4.5 to 1 for text and 3 to 1 for marks. The six series colors, in this order, also passed a check for color blind readers, with a distance (OKLab, times 100) of at least 10 between neighbors in both themes. A new color or order needs the same check. Series also differ by their dashes, or by the pattern of their bars, so color is never the only sign.

## The Chart.js file

There is one pinned copy, served from our own static files and never from a CDN.

| | |
| --- | --- |
| File | `apps/charts/static/charts/vendor/chartjs/chart-4.6.4.umd.min.js` |
| Version | 4.6.4 |
| License | MIT, in `LICENSE.md` beside the file |
| Source | `dist/chart.umd.min.js` in <https://registry.npmjs.org/chart.js/-/chart.js-4.6.4.tgz> |
| Package integrity | `sha512-gY/VvLgTTN1lLn3CPDjkaNp3SGj8rYbE0mQy3DAGJO4Gi8wyRz3045j8srUntjZpJCwErHBJ/bww1X9OGnZdAQ==` |
| sha256 of the npm file | `372b48e7d4d88925b6209150e6089664f6fa8665bddf265d9996498c4d9f1f2f` |
| sha256 of our file | `4d8b806445090302b5726da87680c1ce1a93de0456939203d1c715f23852e544` |

Our file is the npm file without its last line, a comment that names a source map. `collectstatic` fails when that map is missing, and the map is 1 MB. `test_vendored_library.py` puts the line back and checks the npm file's sha256, so nothing else can differ.

pip-audit does not cover this file. Look at the [Chart.js advisories](https://github.com/chartjs/Chart.js/security/advisories) by hand before each release that changes the charts, and when an advisory is announced.

To upgrade:

1. Download the new package with `npm pack chart.js@<version>` in an empty directory. Check that the sha512 of the file is the `dist.integrity` that `npm view chart.js@<version>` shows.
2. Copy `dist/chart.umd.min.js` without its last line, and `LICENSE.md`. Delete the old file.
3. Change the name in `templates/charts/head.html`, the version and sha256 in `test_vendored_library.py`, the table above, and the Stack line in `CLAUDE.md`.
4. Read the release notes for changes to `update()`, tooltips, and scales. `charts.js` relies on `update()` running the last pointer event again.
5. Open the demo page in a real browser with `CSP_REPORT_ONLY=false`. Check light and dark, a hover value during a refresh, a swap, and a page 375 px wide. The console must show no policy violation.
