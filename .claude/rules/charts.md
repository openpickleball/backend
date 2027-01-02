---
paths:
  - "apps/charts/**"
  - "docs/charts.md"
---

## Charts

`docs/charts.md` (#805, ADR 0165) shows how to use each component, the refresh and swap contract, and the record of the vendored Chart.js file. Change it in the same pull request as a component.

- `apps/charts` has no models and imports no other OPEN app, its tests aside: they feed it the points and units of `apps.operations`. It reads no row, setting, or clock, and holds no limit: the caller passes the status.
- Never add an inline script, an inline style, an event handler, `|safe`, or `mark_safe`. Numbers reach the browser only through `json_script`. The Content Security Policy does not change for a chart (ADR 0040).
- A gap is a point with a `value` of None, never zero and never a missing time (OD21). `spanGaps` stays off.
- `components.py` makes the text of every value once. The hover value, the summary, and the table all use it, so never format a number in a template or in `charts.js` (axis ticks aside).
- Every derived element id is `<id>--<part>`. A component id cannot hold a double hyphen, so two components never share an element id.
- `Heatmap` (hours by day) and `CategoryHeatmap` (names by day) share their levels, key, and texts. Keep it so.
- Load `charts/head.html` only on pages that show charts, or that a swap can bring charts to.
- After `OpenCharts.refresh()` on a page with HTMX, call `htmx.process()` on the same element. HTMX does not see the links a refresh adds or changes.
- `charts.js` is a global, `window.OpenCharts`, on purpose: an `import` under the hashed static names would load a second copy.
- The canvas box (`data-chart-plot`) belongs to `charts.js`. A refresh never enters it. The box and the canvas have no id, or an HTMX swap breaks the policy (`templates/charts/plot.html`).
- A series may lack only the newest step, as `read_series` returns it, and shows no data there. Any other difference in times raises.
- No test runs `charts.js`. After a change to it, the stylesheet, or Chart.js, open the demo page (`operations/charts/` in the admin, DEBUG on) in a real browser with `CSP_REPORT_ONLY=false`. Check hover, refresh, swap, both themes, and 375 px.
- Change a color only with the contrast test and the check in `docs/charts.md`.
