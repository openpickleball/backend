"""What ``browser.py`` does when Chrome itself fails under a test (#96).

Chrome's network service can crash while a page loads. Chrome starts the
service again but not the lost request, so the page never sends anything.
Most tests here use a stand-in for Chrome, a script that does one thing.
"""

import http.client
import os
import signal
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from apps.embed.tests import browser
from apps.embed.tests.browser import Site, find_chrome, run_page, serve

# The stand-in's helpers. ``start`` is 1 the first time it runs.
STAND_IN = """#!{python} -I
import json, signal, sys, urllib.request
from pathlib import Path

starts = Path(__file__).with_name("starts")
with starts.open("a") as file:
    file.write("x")
start = len(starts.read_text())

def send(result):
    url = sys.argv[-1].rsplit("/", 1)[0] + "/result"
    urllib.request.urlopen(url, json.dumps(result).encode()).close()

def crash():
    print("Network service crashed or was terminated, restarting service.", flush=True)

{does}
"""


@dataclass
class Opened:
    """Opens a page in a stand-in that does ``does``, and counts its starts."""

    folder: Path

    def __call__(self, does: str) -> Any:
        chrome = self.folder / "chrome"
        chrome.write_text(STAND_IN.format(python=sys.executable, does=does))
        chrome.chmod(0o755)
        profile = self.folder / "profile"
        profile.mkdir()
        with serve("127.0.0.1:9") as (site, address):
            return run_page(str(chrome), site, f"{address}/club", profile)

    @property
    def starts(self) -> int:
        return len((self.folder / "starts").read_text())


@pytest.fixture
def opened(tmp_path: Path) -> Opened:
    return Opened(tmp_path)


def test_chrome_that_stops_is_started_again(opened: Opened) -> None:
    with pytest.warns(UserWarning, match="Chrome failed"):
        found = opened('if start == 2: send({"found": 90}); signal.pause()')
    assert found == 90
    assert opened.starts == 2


def test_chrome_that_always_fails_fails_the_test(opened: Opened) -> None:
    with (
        pytest.warns(UserWarning, match="Chrome failed"),
        pytest.raises(pytest.fail.Exception) as failure,
    ):
        opened('sys.exit("No room left.")')
    assert "Chrome failed 3 times" in str(failure.value)
    assert "No room left." in str(failure.value)
    assert opened.starts == 3


def test_an_error_after_a_crash_is_not_the_pages(opened: Opened) -> None:
    """The crash makes the page's own requests fail."""
    with pytest.warns(UserWarning, match="Chrome failed"):
        found = opened(
            "if start == 1: crash()\n"
            'send({"error": "Failed to fetch"} if start == 1 else {"found": 90})\n'
            "signal.pause()"
        )
    assert found == 90
    assert opened.starts == 2


@pytest.mark.parametrize(
    "does",
    [
        'send({"found": 1}); signal.pause()',
        'send({"found": 1}); crash(); signal.pause()',
        'send({"found": 1}); sys.exit(1)',
        # Sent while the failed Chrome is being stopped.
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(send({'found': 1})))\n"
        "crash()\n"
        "while True: signal.pause()",
    ],
    ids=["no crash", "then a crash", "then stopped", "while stopping"],
)
def test_what_a_page_found_is_never_asked_for_again(opened: Opened, does: str) -> None:
    """A wrong height must reach the test's assertion."""
    assert opened(does) == 1
    assert opened.starts == 1


def test_a_pages_own_error_fails_at_once(opened: Opened) -> None:
    with pytest.raises(pytest.fail.Exception, match="No card"):
        opened('send({"error": "No card"}); signal.pause()')
    assert opened.starts == 1


def test_a_silent_page_fails_at_once(
    opened: Opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing says that Chrome failed, so the page did."""
    monkeypatch.setattr(browser, "_SECONDS", 2)
    with pytest.raises(pytest.fail.Exception, match="sent nothing in 2 seconds"):
        opened("signal.pause()")
    assert opened.starts == 1


@dataclass
class Upstream:
    """OPEN, for the real Chrome. Counts the requests. With ``kills`` set, the
    first one kills the network service of the Chrome with that profile."""

    address: str = ""
    kills: Path | None = None
    requests: list[str] = field(default_factory=list)


def _kill_network_service(profile: Path) -> None:
    for arguments in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            command = arguments.read_bytes()
        except OSError:
            continue  # It has stopped.
        if b"network.mojom.NetworkService" in command and (
            f"{profile}/".encode() in command
        ):
            os.kill(int(arguments.parent.name), signal.SIGKILL)


@pytest.fixture
def upstream() -> Iterator[Upstream]:
    state = Upstream()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.requests.append(self.path)
            if state.kills and len(state.requests) == 1:
                _kill_network_service(state.kills)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            """Quiet."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.address = f"127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state
    server.shutdown()
    server.server_close()
    thread.join()


def _measure(upstream: Upstream, profile: Path) -> tuple[Any, Site]:
    with serve(upstream.address) as (site, address):
        site.add(
            "/club",
            """report(async () => {
              await fetch("/embed/x");
              return document.querySelector("div").offsetHeight;
            });""",
            body='<div style="height: 90px"></div>',
        )
        return run_page(find_chrome(), site, f"{address}/club", profile), site


def test_a_real_page_is_opened_once(upstream: Upstream, tmp_path: Path) -> None:
    found, _ = _measure(upstream, tmp_path)
    assert found == 90
    assert len(upstream.requests) == 1


def test_a_real_crash_of_the_network_service_is_survived(
    upstream: Upstream, tmp_path: Path
) -> None:
    upstream.kills = tmp_path
    with pytest.warns(UserWarning, match="Chrome failed"):
        found, site = _measure(upstream, tmp_path)
    assert found == 90
    assert len(upstream.requests) == 2
    # What the failed Chrome asked for is not the page's.
    assert len(site.seen) == 1


def _get(address: str, path: str) -> int:
    connection = http.client.HTTPConnection(urlsplit(address).netloc, timeout=30)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


@pytest.mark.parametrize(
    "path",
    [
        "/embed/x",
        "/embed/v1/card.js?v=2",
        "/embed/v1/card.js?again",
        "/embed/v1/players/P-7KQ2M9/card?theme=auto&size=compact",
        "/static/embed/fonts/card.woff2",
        "/static/embed/card.css",
        "/embed/a.b",
        "/embed/.hidden",
        "/embed/...",
        "/embed/%41b",
        "/embed/x?a=%2F&b=..",
    ],
)
def test_a_path_for_open_is_passed_on(upstream: Upstream, path: str) -> None:
    with serve(upstream.address) as (site, address):
        assert _get(address, path) == 200
    assert upstream.requests == [path]
    assert [seen.path for seen in site.seen] == [path]


@pytest.mark.parametrize(
    "path",
    [
        '/embed/a"b',
        "/embed/{x}",
        "/embed/a<b>",
        "/static/a\\b",
        "/embed/a|b",
        "/embed/a^b",
        "/embed/a`b",
        "/embed/a#b",
        "/static/a?b[c]",
        # A dot segment, literal or percent-encoded, in any mix.
        "/embed/../api/v1/x",
        "/embed/./x",
        "/embed/x/..",
        "/embed/x/.",
        "/embed/..?a",
        "/static/..",
        "/embed/%2e%2e/x",
        "/embed/%2E%2E/x",
        "/embed/%2e./x",
        "/embed/.%2E/x",
        "/embed/%2e/x",
        # A bare or malformed escape, in the path or the query.
        "/embed/%",
        "/embed/%zz",
        "/embed/%2",
        "/embed/x?%",
        "/embed/x?a=%g1",
        # An escaped / or \ in the path, which decodes to a separator.
        "/embed/%2e%2e%2fapi/v1/x",
        "/embed/x%2f..",
        "/embed/x%2F%2e",
        "/embed/a%5cb",
        "/embed/a%5C..",
    ],
)
def test_any_other_path_is_not_passed_on(upstream: Upstream, path: str) -> None:
    """Only paths of safe URL characters go on to OPEN (#492, code scanning)."""
    with serve(upstream.address) as (site, address):
        assert _get(address, path) == 404
    assert upstream.requests == []
    assert site.seen == []
