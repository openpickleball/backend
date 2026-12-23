"""Runs a page of JavaScript checks in the installed headless Chrome (#121).

``Site`` is one local server that answers under two names. A test's page is
at ``http://127.0.0.1:<port>``, and OPEN is at ``http://localhost:<port>``,
which passes safe paths under ``/embed/`` and ``/static/`` on to pytest's
``live_server`` and answers 404 to any other path under them. A browser takes
the two names for two sites. The page's own name passes them on too, so a page
can also load a card it is allowed to look inside.

A page posts what it found to ``/result`` as JSON, so nothing here waits a
fixed time. A Chrome that fails before that is started again.
"""

import http.client
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import warnings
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
# How often to look whether Chrome itself has failed, and how many times to
# start it. It starts a crashed network service again, but not the requests
# that were lost, so the page may never send anything (#96).
_STEP: Final = 0.25
_STARTS: Final = 3
_CRASH: Final = "Network service crashed"
# The only requests passed on to OPEN: an origin-form path under /embed/ or
# /static/, then an optional query, of URL characters that need no quoting
# (RFC 3986 pchar), with % only as an escape of two hex digits. No path
# segment may be . or .., literal or percent-encoded. The path may not
# escape / or \ (%2f, %5c), which decode to separators, so its segments are
# the same before and after the live server decodes it. Any other gets a
# 404 here (#492).
_PCHAR: Final = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})"
_PATH_CHAR: Final = rf"(?:(?!%(?:2[fF]|5[cC])){_PCHAR})"
_SEGMENT: Final = rf"(?!(?:\.|%2[eE]){{1,2}}(?:/|\?|\Z)){_PATH_CHAR}*"
_PASSED_ON: Final = re.compile(
    rf"/(?:embed|static)/{_SEGMENT}(?:/{_SEGMENT})*(?:\?(?:{_PCHAR}|[/?])*)?"
)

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
            path = self.path
            if path.startswith(("/embed/", "/static/")):
                if _PASSED_ON.fullmatch(path):
                    self._pass_on(path)
                else:
                    self._answer(404, {}, b"")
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

        def _pass_on(self, path: str) -> None:
            site.seen.append(
                Seen(self.headers["Host"], path, dict(self.headers.items()))
            )
            upstream = http.client.HTTPConnection(site.upstream, timeout=30)
            try:
                # Where the browser shows it: a card answers by it (ADR 0149).
                dest = self.headers.get("Sec-Fetch-Dest")
                upstream.request(
                    "GET", path, headers={"Sec-Fetch-Dest": dest} if dest else {}
                )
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
    """Open ``url`` in a new headless Chrome and return what its checks found.

    Only a Chrome that failed before the page sent what it found is started
    again. What a page found is always returned, so it is never asked twice.
    """
    for start in range(1, _STARTS + 1):
        # A failed start leaves nothing for the next one.
        site.results = queue.Queue()
        seen = len(site.seen)
        folder = Path(tempfile.mkdtemp(prefix="chrome-", dir=profile))
        result, failure = _run_chrome(chrome, site, url, folder, text_size)
        if result and "found" in result:
            return result["found"]
        # A crash makes the page's own requests fail, so its error says nothing.
        if result and failure != _CRASH:
            pytest.fail(result["error"])
        del site.seen[seen:]
        warnings.warn(f"Chrome failed (start {start}): {failure}", stacklevel=2)
    pytest.fail(
        f"Chrome failed {_STARTS} times before the page sent what it found. "
        f"Chrome said:\n{_said(folder)[-2000:]}"
    )


def _run_chrome(
    chrome: str, site: Site, url: str, folder: Path, text_size: int
) -> tuple[dict[str, Any] | None, str | None]:
    """What the page sent, if anything, and how Chrome failed, if it did."""
    with (folder / "chrome.log").open("wb") as output:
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
                f"--user-data-dir={folder / 'profile'}",
                url,
            ],
            stdout=output,
            stderr=output,
        )
        result, failure = None, None
        end = time.monotonic() + _SECONDS
        try:
            while result is None and failure is None:
                try:
                    result = site.results.get(timeout=_STEP)
                except queue.Empty:
                    if process.poll() is not None:
                        failure = f"it stopped with status {process.returncode}"
                if _CRASH in _said(folder):
                    failure = _CRASH
                if result is None and failure is None and time.monotonic() > end:
                    pytest.fail(
                        f"The page sent nothing in {_SECONDS} seconds. Chrome said:\n"
                        + _said(folder)[-2000:]
                    )
        finally:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    if result is None and not site.results.empty():
        # It arrived while Chrome was being stopped.
        result = site.results.get_nowait()
    return result, failure


def _said(folder: Path) -> str:
    return (folder / "chrome.log").read_text(errors="replace")
