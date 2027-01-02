"""An outgoing request's breadcrumb must keep only the origin (#86).

sentry-sdk 3 names the parts of the URL ``url.full``, ``url.query``, and
``url.fragment``. The scrubber cut only the older ``url``, so an error
after a webhook was sent put the endpoint's whole URL, which can hold a
partner's secret, into the event. The breadcrumb here is the SDK's own, of
a real request to a server on loopback. Made-up data only.
"""

import http.client
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, cast

import pytest
import sentry_sdk
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from config import sentry as open_sentry

MARKERS = ("made-up-path-marker", "made-up-query-marker")


class _Kept(Transport):
    envelopes: list[Envelope] = []  # noqa: RUF012

    def capture_envelope(self, envelope: Envelope) -> None:
        # As the real transport does.
        open_sentry.scrub_envelope_headers(envelope)
        self.envelopes.append(envelope)


class _Server(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def port() -> Iterator[int]:
    server = HTTPServer(("127.0.0.1", 0), _Server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port
    server.shutdown()
    server.server_close()
    thread.join(timeout=10)


@pytest.fixture
def sentry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    real_init = sentry_sdk.init
    _Kept.envelopes = []
    monkeypatch.setattr(
        sentry_sdk,
        "init",
        lambda **options: real_init(**{**options, "transport": _Kept}),
    )
    open_sentry.init_sentry(
        dsn="https://publickey7q@sentry.example.org/1",
        environment="test",
        release=None,
        traces_sample_rate=1.0,
        enable_logs=True,
    )
    yield
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


def _send_then_fail(port: int) -> dict[str, Any]:
    """Make a request, then an error. Returns the request's breadcrumb."""
    with sentry_sdk.isolation_scope():
        connection = http.client.HTTPConnection("localhost", port, timeout=5)
        connection.request("POST", f"/{MARKERS[0]}?token={MARKERS[1]}", body=b"{}")
        connection.getresponse().read()
        connection.close()
        sentry_sdk.capture_message("made-up error")
    sentry_sdk.flush()
    [event] = [
        cast(dict[str, Any], item.payload.json)
        for envelope in _Kept.envelopes
        for item in envelope.items
        if item.type == "event"
    ]
    [crumb] = [
        crumb
        for crumb in event["breadcrumbs"]["values"]
        if crumb.get("category") == "httplib"
    ]
    return cast(dict[str, Any], crumb)


def test_the_sdks_own_breadcrumb_keeps_only_the_origin(sentry: None, port: int) -> None:
    crumb = _send_then_fail(port)

    for marker in MARKERS:
        assert marker not in str(crumb)
        assert marker not in "".join(
            envelope.serialize().decode("utf-8", "replace")
            for envelope in _Kept.envelopes
        )
    assert f"http://localhost:{port}" in crumb["data"].values()


@pytest.mark.parametrize("key", ["url.path", "url.query", "url.fragment"])
def test_the_other_parts_of_the_url_are_dropped(key: str) -> None:
    crumb = {
        "category": "httplib",
        "data": {key: MARKERS[0], "url.full": f"https://h.example.org/{MARKERS[0]}"},
    }

    scrubbed = open_sentry._scrub_breadcrumb(crumb)

    assert scrubbed["data"] == {"url.full": "https://h.example.org"}
