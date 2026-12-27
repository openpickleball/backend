/*
 * The Operations pages in the browser (#806, ADR 0165).
 *
 * HTMX turns the tab, range, and tile links into swaps of the panel. This
 * script refreshes the panel every minute, and handles an answer that is
 * not the panel, such as the login page after a link. Without either script, every link
 * still opens a page.
 *
 * A refresh goes through OpenCharts.refresh() (charts.js), which keeps the
 * elements, so an open table, the focus, and a hover value stay. It sends
 * X-Operations-Refresh, so it never makes the session look used (OD27) and
 * the server repeats no expensive check. The browser keeps no page: HTMX
 * stores only the current address, for this browser tab.
 */

const EVERY = 60_000;
const STOPPED = "Refresh stopped. Sign in again or reload the page.";
const PAUSED = "Refresh is paused.";
const FAILED = "Could not refresh. Trying again in a minute.";

const controls = document.getElementById("operations-refresh");
const button = document.getElementById("operations-pause");
const message = document.getElementById("operations-message");

let timer = null;
// When the panel was last read, or a refresh last tried.
let last = Date.now();
let paused = false;
let stopped = false;
let refreshing = false;
// The request of a tab, range, or tile link that is on its way.
let navigation = null;

const currentPanel = () => document.getElementById("operations-panel");

function findPanel(html) {
  return new DOMParser()
    .parseFromString(html, "text/html")
    .querySelector("[data-operations-panel]");
}

function say(text, link = "") {
  if (message.textContent !== text) {
    message.textContent = text;
  }
  if (link) {
    const reload = document.createElement("a");
    reload.href = link;
    reload.textContent = "Reload";
    message.append(" ", reload);
  }
}

/* The timer runs only while a refresh may start. */
function schedule() {
  clearTimeout(timer);
  if (paused || stopped || refreshing || navigation || document.hidden) {
    return;
  }
  // Never longer than EVERY, also when the system clock was set back.
  const wait = Math.min(EVERY, Math.max(0, last + EVERY - Date.now()));
  timer = setTimeout(refresh, wait);
}

/* Puts one answer in the page, and says what to do next. */
function take(panel, xhr) {
  if (panel !== currentPanel()) {
    // Another tab took its place meanwhile.
    return "dropped";
  }
  if ([401, 403, 404].includes(xhr.status)) {
    // 403: the admin session has ended. A refresh is never sent to the
    // login page, because that page would make the session look used.
    return "stopped";
  }
  if (xhr.status !== 200) {
    return "failed";
  }
  const next = findPanel(xhr.responseText);
  if (next?.dataset.url !== panel.dataset.url) {
    // Not the page that was asked for.
    return "stopped";
  }
  window.OpenCharts.refresh(panel, next.innerHTML);
  window.htmx.process(panel);
  return "done";
}

async function refresh() {
  const panel = currentPanel();
  let result = "failed";
  refreshing = true;
  try {
    await window.htmx.ajax("GET", panel.dataset.url, {
      source: panel,
      headers: { "X-Operations-Refresh": "true" },
      // In place of HTMX's own swap. An error in here must not leave it:
      // HTMX would then never settle the promise.
      handler: (_element, info) => {
        try {
          result = take(panel, info.xhr);
        } catch (error) {
          console.warn("The page could not be refreshed.", error);
        }
      },
    });
  } catch {
    // No answer in time, no connection, or a link was followed meanwhile.
    if (navigation || panel !== currentPanel()) {
      result = "dropped";
    }
  }
  refreshing = false;
  if (result !== "dropped") {
    last = Date.now();
  }
  if (result === "stopped") {
    stopped = true;
    say(STOPPED, panel.dataset.url);
  } else if (!paused && result !== "dropped") {
    say(result === "failed" ? FAILED : "");
  }
  schedule();
}

/* Tabs, ranges, and tiles: HTMX swaps the panel. */

const isLink = (event) => event.detail.requestConfig?.boosted;

document.addEventListener("htmx:beforeRequest", (event) => {
  if (isLink(event)) {
    navigation = event.detail.xhr;
    clearTimeout(timer);
  }
});

document.addEventListener("htmx:afterRequest", (event) => {
  if (event.detail.xhr === navigation) {
    navigation = null;
    schedule();
  }
});

function openAsPage(event) {
  window.location.assign(event.detail.requestConfig.path);
}

document.addEventListener("htmx:beforeSwap", (event) => {
  if (!findPanel(event.detail.serverResponse)) {
    // The login page after the session ended, or an error. Opened as a
    // page, the login page leads back to this address.
    event.preventDefault();
    openAsPage(event);
  }
});

for (const name of ["htmx:sendError", "htmx:timeout"]) {
  document.addEventListener(name, (event) => {
    if (isLink(event)) {
      openAsPage(event);
    }
  });
}

document.addEventListener("htmx:afterSwap", (event) => {
  last = Date.now();
  // The answer shows that the session is still good.
  stopped = false;
  say(paused ? PAUSED : "");
  if (document.activeElement === document.body) {
    // Safari does not focus a link that is clicked, and a tile is gone
    // after its click. This must not scroll the page.
    const link =
      document.getElementById(event.detail.requestConfig.elt.id) ??
      currentPanel().querySelector('[aria-current="page"]');
    link?.focus({ preventScroll: true });
  }
});

/* Pausing. */

button.addEventListener("click", () => {
  paused = !paused;
  button.setAttribute("aria-pressed", String(paused));
  if (!stopped) {
    say(paused ? PAUSED : "");
  }
  schedule();
});

document.addEventListener("visibilitychange", schedule);

controls.hidden = false;
schedule();
