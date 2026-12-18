"""Runs a page of JavaScript checks in the installed headless Chrome (#121).

``Site`` is one local server that answers under two names. A test's page is
at ``http://127.0.0.1:<port>``, and OPEN is at ``http://localhost:<port>``,
which passes ``/embed/`` and ``/static/`` on to pytest's ``live_server``. A
browser takes the two names for two sites. The page's own name passes them on
too, so a page can also load a card it is allowed to look inside.

A page posts what it found to ``/result`` as JSON, so nothing here waits a
fixed time.
"""

import http.client
import os
import queue
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import loads
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

import pytest

# What the ``open_page`` fixture gives a test.
type Open = Callable[..., Any]

_CHROMES: Final = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
)
_SECONDS: Final = 90

# Helpers every page has.
_LIBRARY: Final = """
const OPEN = `http://localhost:${location.port}`;
// Runs the checks and sends what they return, or the error.
const report = async (checks) => {
  let found;
  try {
    found = { found: await checks() };
  } catch (error) {
    found = { error: `${error}\\n${error.stack}` };
  }
  await fetch("/result", { method: "POST", body: JSON.stringify(found) });
};
const loadScript = (src) => new Promise((resolve, reject) => {
  const script = document.createElement("script");
  script.src = src;
  script.async = true;
  script.onload = resolve;
  script.onerror = () => reject(new Error(`No script at ${src}`));
  document.head.append(script);
});
// Long enough for the element to have done all it does after a change.
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const frameOf = (card) => card.shadowRoot.querySelector("iframe");
// The next time a frame inside the card has loaded.
const loaded = (card) => new Promise((resolve) => {
  card.shadowRoot.addEventListener("load", resolve, { capture: true, once: true });
});
const newCard = (attributes = {}) => {
  const card = document.createElement("open-rating-card");
  for (const [name, value] of Object.entries(attributes)) {
    card.setAttribute(name, value);
  }
  return card;
};
"""


@dataclass(frozen=True)
class Page:
    html: str
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Seen:
    """One request for OPEN, under either name."""

    host: str
    path: str
    headers: Mapping[str, str]


@dataclass
class Site:
    """The two-name server. ``pages`` maps a path to what it answers."""

    upstream: str
    pages: dict[str, Page] = field(default_factory=dict)
    seen: list[Seen] = field(default_factory=list)
    results: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)

    def add(
        self,
        path: str,
        script: str,
        *,
        body: str = "",
        head: str = "",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """A page whose checks are ``script``, a file of its own, so that a
        strict policy can allow it."""
        self.pages[f"{path}.js"] = Page(
            _LIBRARY + script, {"Content-Type": "text/javascript"}
        )
        self.pages[path] = Page(
            f'<!doctype html><html lang="en"><head><title>A club</title>{head}</head>'
            f'<body>{body}<script src="{path}.js"></script></body></html>',
            headers or {},
        )


def _handler(site: Site) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith(("/embed/", "/static/")):
                self._pass_on()
                return
            page = site.pages.get(urlsplit(self.path).path)
            if page is None:
                self._answer(404, {}, b"")
                return
            headers = {"Content-Type": "text/html; charset=utf-8", **page.headers}
            self._answer(200, headers, page.html.encode())

        def do_POST(self) -> None:
            length = int(self.headers["Content-Length"])
            site.results.put(loads(self.rfile.read(length)))
            self._answer(204, {}, b"")

        def _pass_on(self) -> None:
            site.seen.append(
                Seen(self.headers["Host"], self.path, dict(self.headers.items()))
            )
            upstream = http.client.HTTPConnection(site.upstream, timeout=30)
            try:
                upstream.request("GET", self.path)
                response = upstream.getresponse()
                kept = {
                    name: value
                    for name, value in response.getheaders()
                    if name.lower() not in {"connection", "content-length", "date"}
                }
                self._answer(response.status, kept, response.read())
            finally:
                upstream.close()

        def _answer(self, status: int, headers: Mapping[str, str], body: bytes) -> None:
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            """Quiet."""

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        """Chrome drops connections when it stops: not worth a traceback."""


def find_chrome() -> str:
    """The installed Chrome. Skips the test without one, but never in CI."""
    for name in _CHROMES:
        if path := shutil.which(name):
            return path
    if os.environ.get("CI"):
        pytest.fail("CI has no Chrome, so the rating card's script is not tested.")
    pytest.skip("No Chrome or Chromium is installed.")


@contextmanager
def serve(upstream: str) -> Iterator[tuple[Site, str]]:
    """The site, and the address of its pages."""
    site = Site(upstream)
    server = _Server(("127.0.0.1", 0), _handler(site))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield site, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def run_page(
    chrome: str, site: Site, url: str, profile: Path, *, text_size: int = 16
) -> Any:
    """Open ``url`` in a new headless Chrome and return what its checks found."""
    log = profile / "chrome.log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [
                chrome,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--disable-background-networking",
                "--disable-component-update",
                "--no-first-run",
                "--no-default-browser-check",
                "--no-proxy-server",
                "--window-size=1200,900",
                f"--blink-settings=defaultFontSize={text_size}",
                f"--user-data-dir={profile / 'profile'}",
                url,
            ],
            stdout=output,
            stderr=output,
        )
        try:
            result = site.results.get(timeout=_SECONDS)
        except queue.Empty:
            pytest.fail(
                f"The page sent nothing in {_SECONDS} seconds. Chrome said:\n"
                + log.read_text(errors="replace")[-2000:]
            )
        finally:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    if "error" in result:
        pytest.fail(result["error"])
    return result["found"]
