/*
 * Draws the Operations charts with Chart.js (#805, ADR 0165).
 *
 * The page holds each chart as a hidden box with a canvas, a JSON block
 * (json_script), a summary, and a table. This script shows the box and
 * draws the canvas. The Content Security Policy allows no inline script,
 * no inline style, and no eval, and this needs none of them.
 *
 * window.OpenCharts has two functions:
 *
 * - sync(): make the charts match the page. It runs by itself after any
 *   change to the page's elements, so a swap needs no hook.
 * - refresh(target, html): put new values into a panel without replacing
 *   its elements, so an open hover value, an open table, the scroll
 *   position, and the keyboard focus all stay.
 *
 * They are a global, not exports. Collected static files have a hash in
 * their names, so another script's import would name a different URL and
 * load a second copy of this file with charts of its own.
 */

const DAY = 86_400_000;
const HOUR = 3_600_000;
const MINUTE = 60_000;
const MONDAY = Date.UTC(1970, 0, 5);
const FAILED = "This chart could not be drawn. The table has its values.";
// Series differ by their dashes, or by the pattern of their bars, as well
// as by color.
const DASHES = [[], [8, 4], [2, 3], [12, 3, 2, 3], [5, 5], [1, 5]];
const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");

// canvas -> { chart, kind, text, payload, theme }
const charts = new Map();

/* Colors, from the stylesheet, so they follow the admin's theme. */

function readTheme(canvas) {
  const style = getComputedStyle(canvas);
  const read = (name) => style.getPropertyValue(`--chart-${name}`).trim();
  return {
    surface: read("surface"),
    text: read("text"),
    quiet: read("text-quiet"),
    edge: read("edge"),
    grid: read("grid"),
    series: DASHES.map((_, index) => read(`series-${index + 1}`)),
    font: style.fontFamily,
  };
}

/* The fill of a bar: its color, with lines or dots from the second on. */
function barFill(color, surface, index) {
  if (index === 0) {
    return color;
  }
  const size = 8;
  const tile = document.createElement("canvas");
  tile.width = size;
  tile.height = size;
  const context = tile.getContext("2d");
  context.fillStyle = color;
  context.fillRect(0, 0, size, size);
  context.strokeStyle = surface;
  context.fillStyle = surface;
  context.lineWidth = 1.5;
  const line = (x1, y1, x2, y2) => {
    context.beginPath();
    context.moveTo(x1, y1);
    context.lineTo(x2, y2);
    context.stroke();
  };
  if (index === 1 || index === 4) {
    line(-2, 2, 2, -2);
    line(0, size, size, 0);
    line(size - 2, size + 2, size + 2, size - 2);
  }
  if (index === 2 || index === 4) {
    line(-2, size - 2, 2, size + 2);
    line(0, 0, size, size);
    line(size - 2, -2, size + 2, 2);
  }
  if (index === 3) {
    context.fillRect(1, 1, 2, 2);
    context.fillRect(5, 5, 2, 2);
  }
  if (index === 5) {
    line(4, 0, 4, size);
  }
  return context.createPattern(tile, "repeat");
}

/* Text that has to fit. */

function shorten(text, most) {
  if (text.length <= most) {
    return text;
  }
  const kept = Math.max(most - 1, 2);
  const end = Math.floor(kept / 2);
  return `${text.slice(0, kept - end)}\u2026${text.slice(text.length - end)}`;
}

/* A hover value is drawn inside the canvas, so a long line is wrapped. */
function wrap(text, chart) {
  const most = Math.max(Math.floor((chart.width - 50) / 7), 12);
  const lines = [""];
  for (const word of text.split(" ")) {
    let rest = word;
    const last = lines[lines.length - 1];
    if (last && last.length + 1 + rest.length <= most) {
      lines[lines.length - 1] = `${last} ${rest}`;
      continue;
    }
    if (last) {
      lines.push("");
    }
    while (rest.length > most) {
      lines[lines.length - 1] = rest.slice(0, most);
      lines.push("");
      rest = rest.slice(most);
    }
    lines[lines.length - 1] = rest;
  }
  return lines;
}

function tickText(value, suffix) {
  return `${value.toLocaleString("en-US", { maximumFractionDigits: 6 })}${suffix}`;
}

/* The time axis: a plain number scale in milliseconds, with ticks at
 * round UTC times. */

const STEPS = [
  ...[5, 10, 15, 30].map((count) => count * MINUTE),
  ...[1, 2, 3, 4, 6, 8, 12].map((count) => count * HOUR),
  ...[1, 2, 3, 7, 14].map((count) => count * DAY),
];

function monthTicks(min, max, months) {
  const first = new Date(min);
  const ticks = [];
  let month = Math.ceil(first.getUTCMonth() / months) * months;
  for (;;) {
    const at = Date.UTC(first.getUTCFullYear(), month, 1);
    if (at > max) {
      return ticks;
    }
    if (at >= min) {
      ticks.push(at);
    }
    month += months;
  }
}

/* No tick is finer than the points themselves. Weeks start on a Monday, as
 * weekly points do. The epoch was a Thursday. */
function timeTicks(min, max, width, least) {
  const most = Math.max(Math.floor(width / 56), 2);
  for (const step of STEPS.filter((some) => some >= least)) {
    const origin = step >= 7 * DAY ? MONDAY : 0;
    const first = Math.ceil((min - origin) / step) * step + origin;
    const count = Math.floor((max - first) / step) + 1;
    if (count <= most) {
      return Array.from({ length: Math.max(count, 0) }, (_, n) => first + n * step);
    }
  }
  for (const months of [1, 2, 3, 4, 6]) {
    const ticks = monthTicks(min, max, months);
    if (ticks.length <= most) {
      return ticks;
    }
  }
  return monthTicks(min, max, 12);
}

function timeTickText(value, ticks) {
  const at = new Date(value);
  const step = ticks.length > 1 ? ticks[1].value - ticks[0].value : 0;
  if (step >= 28 * DAY) {
    return at.getUTCMonth() === 0
      ? String(at.getUTCFullYear())
      : MONTHS[at.getUTCMonth()];
  }
  if (value % DAY === 0) {
    return `${MONTHS[at.getUTCMonth()]} ${at.getUTCDate()}`;
  }
  return at.toISOString().slice(11, 16);
}

function dateRange(times) {
  const day = (at) => new Date(at).toISOString().slice(0, 10);
  const first = day(times[0]);
  const last = day(times[times.length - 1]);
  return first === last ? `${first}, UTC` : `${first} to ${last}, UTC`;
}

/* The threshold and marker lines, with their labels. */

function drawText(context, text, x, y, theme) {
  context.lineWidth = 4;
  context.lineJoin = "round";
  context.strokeStyle = theme.surface;
  context.strokeText(text, x, y);
  context.fillStyle = theme.text;
  context.fillText(text, x, y);
}

function referenceLines(entry) {
  return {
    id: "openReferenceLines",
    beforeDatasetsDraw(chart) {
      if (entry.kind !== "bars") {
        this.threshold(chart);
      }
    },
    afterDatasetsDraw(chart) {
      if (entry.kind === "bars") {
        this.threshold(chart);
      }
      this.markers(chart);
      this.thresholdLabel(chart);
    },
    threshold(chart) {
      const { threshold } = entry.payload;
      if (!threshold) {
        return;
      }
      const { ctx, chartArea, scales } = chart;
      const y = scales.y.getPixelForValue(threshold.value);
      ctx.save();
      ctx.strokeStyle = entry.theme.quiet;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(chartArea.left, y);
      ctx.lineTo(chartArea.right, y);
      ctx.stroke();
      ctx.restore();
    },
    thresholdLabel(chart) {
      const { threshold } = entry.payload;
      if (!threshold) {
        return;
      }
      const { ctx, chartArea, scales } = chart;
      const y = scales.y.getPixelForValue(threshold.value);
      ctx.save();
      ctx.font = `12px ${entry.theme.font}`;
      ctx.textAlign = "right";
      // Above the line, or below it when there is no room.
      const above = y - chartArea.top > 18;
      ctx.textBaseline = above ? "bottom" : "top";
      const most = Math.floor((chartArea.right - chartArea.left) / 7);
      drawText(
        ctx,
        shorten(threshold.label, most),
        chartArea.right - 4,
        above ? y - 3 : y + 4,
        entry.theme,
      );
      ctx.restore();
    },
    markers(chart) {
      const { ctx, chartArea, scales } = chart;
      ctx.save();
      ctx.font = `12px ${entry.theme.font}`;
      ctx.textBaseline = "bottom";
      ctx.textAlign = "left";
      // Labels sit above the plot, in the padding options() leaves.
      const most = Math.floor((chartArea.right - chartArea.left) / 14);
      // A bar is centered on the start of its step, so half a step earlier
      // puts a marker inside the bar of its own step.
      const earlier = entry.kind === "bars" ? entry.payload.step / 2 : 0;
      let free = chartArea.left;
      for (const marker of entry.payload.markers) {
        const x = Math.round(scales.x.getPixelForValue(marker.at - earlier)) + 0.5;
        ctx.strokeStyle = entry.theme.quiet;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, chartArea.top - 4);
        ctx.lineTo(x, chartArea.bottom);
        ctx.stroke();
        const text = shorten(marker.label, most);
        const width = ctx.measureText(text).width;
        const left = Math.min(x, chartArea.right - width);
        // A label that would touch the one before it is left out. The
        // summary lists every marker.
        if (left >= free) {
          drawText(ctx, text, left, chartArea.top - 5, entry.theme);
          free = left + width + 8;
        }
      }
      ctx.restore();
    },
  };
}

/* What Chart.js gets: one function for the data, one for the options. */

/* A line through one point draws nothing, so that point gets a dot. An
 * incomplete point gets a ring. */
function pointSizes(series) {
  const { values, incomplete } = series;
  return values.map((value, index) => {
    if (value === null) {
      return 0;
    }
    const alone =
      (values[index - 1] ?? null) === null && (values[index + 1] ?? null) === null;
    return alone || incomplete[index] ? 3 : 0;
  });
}

function timeDatasets({ kind, payload, theme }) {
  return payload.series.map((series, index) => {
    const color = theme.series[index];
    const data = series.values.map((y, at) => ({ x: payload.times[at], y }));
    if (kind === "bars") {
      return {
        type: "bar",
        label: series.label,
        data,
        backgroundColor: barFill(color, theme.surface, index),
        // The gap between two parts of a bar.
        borderColor: theme.surface,
        borderWidth: { top: 2 },
        maxBarThickness: 24,
        categoryPercentage: 0.9,
        barPercentage: 1,
      };
    }
    return {
      type: "line",
      label: series.label,
      data,
      borderColor: color,
      borderWidth: 2,
      borderDash: DASHES[index],
      // The colors are six-digit hex, so two more digits are the opacity.
      backgroundColor: `${color}26`,
      fill: kind === "area" ? "origin" : false,
      pointRadius: pointSizes(series),
      pointHoverRadius: 4,
      pointBorderColor: color,
      pointBorderWidth: 2,
      pointBackgroundColor: series.incomplete.map((some) =>
        some ? theme.surface : color,
      ),
      pointHoverBackgroundColor: color,
      spanGaps: false,
    };
  });
}

function data(entry) {
  const { kind, payload, theme } = entry;
  if (kind !== "ranking") {
    return { datasets: timeDatasets(entry) };
  }
  return {
    labels: payload.labels,
    datasets: [
      {
        type: "bar",
        label: payload.xLabel,
        data: payload.values,
        backgroundColor: theme.series[0],
        borderRadius: { topRight: 4, bottomRight: 4 },
        maxBarThickness: 20,
        categoryPercentage: 0.9,
        barPercentage: 0.9,
      },
    ],
  };
}

function valueScale(entry, title) {
  const { payload, theme } = entry;
  const whole = (payload.series ?? [payload]).every((series) =>
    series.values.every((value) => value === null || Number.isInteger(value)),
  );
  return {
    type: "linear",
    beginAtZero: true,
    suggestedMax: payload.threshold?.value,
    suggestedMin: payload.threshold?.value,
    border: { color: theme.edge },
    grid: { color: theme.grid },
    title: { display: true, text: title, color: theme.quiet },
    ticks: {
      color: theme.quiet,
      maxTicksLimit: 6,
      maxRotation: 0,
      ...(whole && !payload.suffix ? { precision: 0 } : {}),
      callback: (value) => tickText(value, payload.suffix),
    },
  };
}

function timeScale({ kind, payload, theme }) {
  const { times, step, markers } = payload;
  const last = times[times.length - 1];
  // Room for a whole bar at both ends, and for one lone point.
  const wider = kind === "bars" || times.length === 1 ? step / 2 : 0;
  return {
    type: "linear",
    // Bars would add a second margin of their own.
    offset: false,
    min: times[0] - wider,
    // A marker may be in the newest step, after its point. The bar of that
    // step already has the room.
    max:
      kind === "bars"
        ? last + wider
        : Math.max(last + wider, ...markers.map((marker) => marker.at)),
    border: { color: theme.edge },
    grid: { display: false },
    title: { display: true, text: dateRange(times), color: theme.quiet },
    afterBuildTicks: (axis) => {
      axis.ticks = timeTicks(axis.min, axis.max, axis.width, step).map(
        (value) => ({ value }),
      );
    },
    ticks: {
      autoSkip: false,
      maxRotation: 0,
      color: theme.quiet,
      callback: (value, _index, ticks) => timeTickText(value, ticks),
    },
  };
}

function scales(entry) {
  const { kind, payload, theme } = entry;
  if (kind === "sparkline") {
    return {
      x: {
        type: "linear",
        display: false,
        // One lone point needs a range around it to have a place.
        min: payload.times[0] - (payload.times.length === 1 ? HOUR : 0),
        max: payload.times[payload.times.length - 1] +
          (payload.times.length === 1 ? HOUR : 0),
      },
      y: { type: "linear", display: false, beginAtZero: true, grace: "5%" },
    };
  }
  if (kind === "ranking") {
    return {
      x: valueScale(entry, payload.xLabel),
      y: {
        type: "category",
        border: { color: theme.edge },
        grid: { display: false },
        ticks: {
          autoSkip: false,
          color: theme.text,
          callback(_value, index) {
            const most = Math.max(Math.floor((this.chart.width * 0.4) / 7), 8);
            return shorten(payload.labels[index], most);
          },
        },
      },
    };
  }
  const stacked = kind === "bars";
  return {
    x: { ...timeScale(entry), stacked },
    y: { ...valueScale(entry, payload.yLabel), stacked },
  };
}

function options(entry) {
  const { kind, payload, theme } = entry;
  const ranking = kind === "ranking";
  const small = kind === "sparkline";
  const legend = window.Chart.defaults.plugins.legend.labels.generateLabels;
  return {
    animation: false,
    responsive: true,
    maintainAspectRatio: false,
    normalized: true,
    parsing: ranking ? undefined : false,
    indexAxis: ranking ? "y" : "x",
    color: theme.text,
    interaction: { mode: "index", axis: ranking ? "y" : "x", intersect: false },
    layout: {
      padding: { top: payload.markers?.length ? 20 : 4, right: small ? 4 : 8 },
    },
    scales: scales(entry),
    plugins: {
      legend: {
        display: !ranking && !small && payload.series.length > 1,
        position: "bottom",
        align: "start",
        // Hiding a series by a click would work with a mouse only, and the
        // summary and table would no longer match.
        onClick: () => {},
        labels: {
          color: theme.text,
          boxWidth: 28,
          usePointStyle: kind !== "bars",
          pointStyle: "line",
          pointStyleWidth: 36,
          generateLabels: (chart) =>
            legend(chart).map((item) => ({
              ...item,
              text: shorten(item.text, Math.max(Math.floor(chart.width / 9), 12)),
            })),
        },
      },
      tooltip: {
        backgroundColor: theme.surface,
        titleColor: theme.text,
        bodyColor: theme.text,
        borderColor: theme.edge,
        borderWidth: 1,
        padding: small ? 4 : 8,
        caretSize: small ? 0 : 5,
        displayColors: !ranking && !small,
        titleMarginBottom: small ? 2 : 6,
        callbacks: {
          title: ([item]) =>
            item &&
            wrap(
              ranking
                ? payload.labels[item.dataIndex]
                : payload.timeTexts[item.dataIndex],
              item.chart,
            ),
          label: (item) => {
            if (ranking) {
              return payload.texts[item.dataIndex];
            }
            const series = payload.series[item.datasetIndex];
            const text = series.texts[item.dataIndex];
            return small ? text : wrap(`${series.label}: ${text}`, item.chart);
          },
          labelColor: (item) => ({
            backgroundColor: item.dataset.borderColor,
            borderColor: theme.surface,
            ...(kind === "bars"
              ? { backgroundColor: theme.series[item.datasetIndex] }
              : {}),
          }),
        },
      },
    },
  };
}

/* Drawing */

function blockOf(canvas) {
  const component = canvas.closest(".chart");
  return component?.querySelector('script[type="application/json"]') ?? null;
}

function showMessage(canvas, text) {
  const box = canvas.parentElement;
  let message = box.querySelector(".chart-message");
  if (!text) {
    message?.remove();
    canvas.hidden = false;
    return;
  }
  canvas.hidden = true;
  box.hidden = false;
  if (!message) {
    message = document.createElement("p");
    message.className = "chart-message";
    box.append(message);
  }
  message.textContent = text;
}

/* New values go into the dataset objects Chart.js already has. It keeps a
 * dataset's state by that object, and update() runs the last pointer event
 * again, so an open hover value stays open with the new numbers. */
function apply(entry) {
  const { chart } = entry;
  const next = data(entry);
  chart.data.labels = next.labels ?? [];
  const { datasets } = chart.data;
  next.datasets.forEach((dataset, index) => {
    if (datasets[index]) {
      Object.assign(datasets[index], dataset);
    } else {
      datasets.push(dataset);
    }
  });
  datasets.length = next.datasets.length;
  chart.options = options(entry);
  chart.update("none");
}

function draw(canvas, text) {
  const entry = charts.get(canvas) ?? { chart: null };
  entry.text = text;
  charts.set(canvas, entry);
  // One chart that fails must not stop the others.
  try {
    if (!window.Chart) {
      throw new Error("Chart.js did not load.");
    }
    entry.payload = JSON.parse(text);
    const { kind } = entry.payload;
    if (entry.chart && entry.kind !== kind) {
      entry.chart.destroy();
      entry.chart = null;
    }
    entry.kind = kind;
    entry.theme = readTheme(canvas);
    window.Chart.defaults.font.family = entry.theme.font;
    const box = canvas.parentElement;
    box.hidden = false;
    // A ranking is as tall as its rows. The policy allows a style set
    // through the element's own object, not one in the page.
    box.style.height =
      kind === "ranking" ? `${entry.payload.labels.length * 28 + 64}px` : "";
    showMessage(canvas, "");
    if (entry.chart) {
      apply(entry);
    } else {
      entry.chart = new window.Chart(canvas, {
        data: data(entry),
        options: options(entry),
        plugins: ["ranking", "sparkline"].includes(kind) ? [] : [referenceLines(entry)],
      });
    }
  } catch (error) {
    console.warn("A chart could not be drawn.", error);
    window.Chart?.getChart(canvas)?.destroy();
    entry.chart = null;
    canvas.parentElement.style.height = "";
    showMessage(canvas, FAILED);
  }
}

function sync() {
  for (const [canvas, entry] of charts) {
    if (!canvas.isConnected) {
      entry.chart?.destroy();
      charts.delete(canvas);
    }
  }
  for (const canvas of document.querySelectorAll("[data-chart-plot] > canvas")) {
    const text = blockOf(canvas)?.textContent ?? "";
    if (charts.get(canvas)?.text !== text) {
      draw(canvas, text);
    }
  }
}

function redraw() {
  for (const [canvas, entry] of charts) {
    draw(canvas, entry.text);
  }
}

/* Refresh: make the live elements match new HTML, keeping each one. */

/* What names an element among its siblings: its id. The canvas box has no
 * id (templates/charts/plot.html says why), and a parent has only one. */
function keyOf(node) {
  if (node.nodeType !== Node.ELEMENT_NODE) {
    return "";
  }
  return node.hasAttribute("data-chart-plot") ? "data-chart-plot" : node.id;
}

/* How well a live node without a key fits a new one. Zero is not at all. An
 * element that holds the same ids is the same wrapper, whatever is around
 * it, and text counts least, since most of it is space between elements. */
function fit(live, fresh) {
  if (live.name !== fresh.name) {
    return 0;
  }
  if (!live.element) {
    return 1;
  }
  const shared = live.ids.some((id) => fresh.ids.includes(id));
  return 10 + (live.className === fresh.className ? 20 : 0) + (shared ? 100 : 0);
}

function describe(node) {
  const element = node.nodeType === Node.ELEMENT_NODE;
  return {
    node,
    element,
    name: node.nodeName,
    className: element ? node.getAttribute("class") : null,
    ids: element ? [...node.querySelectorAll("[id]")].map((child) => child.id) : [],
  };
}

/* Pair the nodes without a key, in order, so that the pairs fit best in
 * total. A node that came or went then never shifts the ones after it. */
function pairUnkeyed(live, fresh, matches) {
  const old = live.map(describe);
  const next = fresh.map(describe);
  // Equal nodes at both ends need no search: most refreshes stop here.
  const same = (one, other) =>
    one.name === other.name &&
    one.className === other.className &&
    ((one.ids.length === 0 && other.ids.length === 0) ||
      one.ids.some((id) => other.ids.includes(id)));
  while (old.length && next.length && same(old[0], next[0])) {
    matches.set(next.shift().node, old.shift().node);
  }
  while (old.length && next.length && same(old.at(-1), next.at(-1))) {
    matches.set(next.pop().node, old.pop().node);
  }
  // best[i][j]: the best total for the nodes from i and from j on.
  const best = Array.from({ length: old.length + 1 }, () =>
    new Array(next.length + 1).fill(0),
  );
  for (let i = old.length - 1; i >= 0; i -= 1) {
    for (let j = next.length - 1; j >= 0; j -= 1) {
      const score = fit(old[i], next[j]);
      best[i][j] = Math.max(
        best[i + 1][j],
        best[i][j + 1],
        score && score + best[i + 1][j + 1],
      );
    }
  }
  let i = 0;
  let j = 0;
  while (i < old.length && j < next.length) {
    const score = fit(old[i], next[j]);
    if (score && best[i][j] === score + best[i + 1][j + 1]) {
      matches.set(next[j].node, old[i].node);
      i += 1;
      j += 1;
    } else if (best[i][j] === best[i + 1][j]) {
      i += 1;
    } else {
      j += 1;
    }
  }
}

/* new node -> the live node to reuse for it. An element with a key matches
 * the same key only. */
function matchChildren(live, fresh) {
  const matches = new Map();
  const keyed = new Map();
  for (const node of live.childNodes) {
    const key = keyOf(node);
    if (key && !keyed.has(key)) {
      keyed.set(key, node);
    }
  }
  for (const node of fresh.childNodes) {
    const found = keyed.get(keyOf(node));
    if (found && found.nodeName === node.nodeName) {
      matches.set(node, found);
      keyed.delete(keyOf(node));
    }
  }
  const unkeyed = (parent) => [...parent.childNodes].filter((node) => !keyOf(node));
  pairUnkeyed(unkeyed(live), unkeyed(fresh), matches);
  return matches;
}

/* The nodes that stay where they are while the others move around them. A
 * move takes the focus and the scroll position, so the largest set in the
 * right order stays, counted by what it holds. */
function nodesThatStay(live, wanted) {
  const place = new Map([...live.childNodes].map((node, index) => [node, index]));
  const places = wanted.map((node) => place.get(node));
  if (places.every((at, index) => index === 0 || places[index - 1] < at)) {
    return new Set(wanted);
  }
  const weigh = (node) =>
    node.nodeType === Node.ELEMENT_NODE
      ? 1000 +
        node.querySelectorAll("*").length +
        (node.contains(document.activeElement) ? 1_000_000 : 0)
      : 1;
  const best = [];
  wanted.forEach((node, index) => {
    let before = null;
    for (let other = 0; other < index; other += 1) {
      if (
        places[other] < places[index] &&
        (!before || best[other].total > before.total)
      ) {
        before = best[other];
      }
    }
    best.push({ node, before, total: weigh(node) + (before?.total ?? 0) });
  });
  const stay = new Set();
  let last = best.reduce((one, other) => (other.total > one.total ? other : one));
  for (; last; last = last.before) {
    stay.add(last.node);
  }
  return stay;
}

function updateAttributes(live, fresh) {
  // Whether a table is open belongs to the reader, not to the server.
  const isOpen = (name) => name === "open" && live.nodeName === "DETAILS";
  for (const { name } of [...live.attributes]) {
    if (!fresh.hasAttribute(name) && !isOpen(name)) {
      live.removeAttribute(name);
    }
  }
  for (const { name, value } of fresh.attributes) {
    if (live.getAttribute(name) !== value && !isOpen(name)) {
      live.setAttribute(name, value);
    }
  }
}

function updateNode(live, fresh) {
  if (live.nodeType !== Node.ELEMENT_NODE) {
    if (live.data !== fresh.data) {
      live.data = fresh.data;
    }
    return;
  }
  // The canvas and its box belong to this script.
  if (live.hasAttribute("data-chart-plot")) {
    return;
  }
  updateAttributes(live, fresh);
  updateChildren(live, fresh);
}

function updateChildren(live, fresh) {
  const matches = matchChildren(live, fresh);
  const kept = new Set(matches.values());
  for (const node of [...live.childNodes]) {
    if (!kept.has(node)) {
      node.remove();
    }
  }
  const wanted = [...fresh.childNodes].map((node) => matches.get(node)).filter(Boolean);
  const stay = nodesThatStay(live, wanted);
  let previous = null;
  for (const node of fresh.childNodes) {
    const match = matches.get(node);
    const placed = match ?? document.importNode(node, true);
    if (!match || !stay.has(match)) {
      live.insertBefore(placed, previous ? previous.nextSibling : live.firstChild);
    }
    previous = placed;
    if (match) {
      updateNode(match, node);
    }
  }
}

function refresh(target, html) {
  const template = document.createElement("template");
  template.innerHTML = html;
  const focused = document.activeElement;
  updateChildren(target, template.content);
  // Moving an element takes the focus from it.
  if (
    focused !== document.activeElement &&
    focused?.isConnected &&
    target.contains(focused)
  ) {
    focused.focus({ preventScroll: true });
  }
  sync();
}

window.OpenCharts = { sync, refresh };

// Both observers run before the next paint, so no old chart is ever seen.
new MutationObserver(sync).observe(document.body, {
  childList: true,
  subtree: true,
});
new MutationObserver(redraw).observe(document.documentElement, {
  attributeFilter: ["data-theme"],
});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", redraw);
sync();
