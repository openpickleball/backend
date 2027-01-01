"""Error events and traces follow the same rule as the logs for the admin's
path (#956, ADR 0045): it is written ``/[admin]``.

A real Sentry client sends to memory (``config/tests/sentry_client.py``) or to
a server on loopback. Made-up paths and hosts only.
"""

import gzip
import importlib
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import pytest
import sentry_sdk
from django.core.handlers.wsgi import WSGIHandler
from django.test import override_settings
from django.urls import NoReverseMatch, clear_url_caches, reverse
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import HttpTransport

import config.urls
from apps.operations import dashboard
from config import sentry as open_sentry
from config.admin import OpenAdminSite
from config.sentry import scrub_text
from config.tests.sentry_client import Captured, everything_sent, items

PRIVATE = "staff-x7k2"
CODE_FIELDS = ("filename", "abs_path", "module", "function", "lineno")
MAX_TEXT = 16384


@contextmanager
def admin_at(stem: str) -> Iterator[None]:
    """The admin really served under ``stem``: the URLconf reads the setting
    when it is imported, so it is loaded again, and once more afterwards."""
    try:
        with override_settings(ADMIN_URL=f"{stem}/"):
            importlib.reload(config.urls)
            clear_url_caches()
            yield
    finally:
        importlib.reload(config.urls)
        clear_url_caches()


@pytest.fixture
def private_admin() -> Iterator[None]:
    with admin_at(PRIVATE):
        yield


def get(path: str) -> str:
    """The status of a GET through the WSGI handler, where the SDK starts a
    request's trace. Django's test client skips it."""
    statuses: list[str] = []

    def start_response(status: str, headers: list[tuple[str, str]], *_: Any) -> Any:
        statuses.append(status)
        return lambda data: None

    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": path,
        "QUERY_STRING": "",
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "HTTP_HOST": "testserver",
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(b""),
        "wsgi.errors": io.StringIO(),
    }
    b"".join(WSGIHandler()(environ, start_response))
    sentry_sdk.get_client().flush()
    return statuses[0]


def assert_unnamed(text: str) -> None:
    """The private path is in the text in no case and in no escaped form."""
    plain = unquote(unquote(text)).replace("\\", "").lower()
    at = plain.find(PRIVATE)
    assert at == -1, plain[max(0, at - 80) : at + 80]


@pytest.fixture
def broken_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every admin page raises, and names its address in many places."""

    def broken(site: OpenAdminSite, request: Any) -> bool:
        path = request.path
        scope = sentry_sdk.get_isolation_scope()
        scope.set_tag("page", path)
        scope.set_context("page", {"path": path, "nested": [{"seen": path.upper()}]})
        scope.set_extra("pages", {path: 1, "relative": path.lstrip("/")})
        scope.fingerprint = ["page", path]
        sentry_sdk.add_breadcrumb(message=f"opened {path}", data={"to": path})
        raise RuntimeError(f"no page at {path} or {quote(path, safe='')}")

    monkeypatch.setattr(OpenAdminSite, "has_permission", broken)


@pytest.mark.django_db
def test_an_error_on_an_admin_page_names_no_admin_path(
    sentry_on: None, private_admin: None, broken_admin: None
) -> None:
    assert get(f"/{PRIVATE}/login/").startswith("500")

    (event,) = [event for event in items("event") if "exception" in event]
    assert event["transaction"] == "/[admin]/login/"
    assert event["request"]["url"] == "http://testserver/[admin]/login/"
    assert event["tags"]["page"] == "/[admin]/login/"
    assert event["fingerprint"] == ["page", "/[admin]/login/"]
    assert event["exception"]["values"][-1]["value"] == (
        "no page at /[admin]/login/ or /[admin]%2Flogin%2F"
    )
    assert_unnamed(everything_sent())


@pytest.mark.django_db
def test_a_trace_of_an_admin_request_names_no_admin_path(
    sentry_on: None, private_admin: None
) -> None:
    assert get(f"/{PRIVATE}/login/").startswith("200")

    spans = [span for payload in items("span") for span in payload["items"]]
    (segment,) = [span for span in spans if span["is_segment"]]
    assert segment["name"] == "/[admin]/login/"
    assert segment["attributes"]["url.path"]["value"] == "/[admin]/login/"
    assert_unnamed(everything_sent())


@pytest.mark.django_db
def test_the_envelope_headers_of_a_trace_name_no_admin_path(
    sentry_on: None, private_admin: None
) -> None:
    get(f"/{PRIVATE}/login/")

    headers = [
        envelope.headers["trace"]
        for envelope in Captured.envelopes
        if any(item.type == "span" for item in envelope.items)
    ]
    assert headers
    for trace in headers:
        assert trace["transaction"] == "/[admin]/login/"
        assert trace["public_key"] == "publickey7q"
        assert len(trace["trace_id"]) == 32
        assert float(trace["sample_rate"]) == 1.0


@pytest.mark.django_db
@pytest.mark.parametrize("stem", [PRIVATE, "operations", "admin", "team/staff-x7k2"])
def test_events_still_group_by_admin_page(
    sentry_on: None, broken_admin: None, stem: str
) -> None:
    with admin_at(stem):
        get(f"/{stem}/login/")
        get(f"/{stem}/operations/")

    names = [event["transaction"] for event in items("event") if "exception" in event]
    assert names == ["/[admin]/login/", "/[admin]/operations/"]


# The place of an error in the code


def _frames_of_an_error_in_operations() -> list[dict[str, Any]]:
    Captured.envelopes = []
    try:
        dashboard.ago(None, None)  # type: ignore[arg-type]
    except AttributeError:
        sentry_sdk.capture_exception()
    sentry_sdk.get_client().flush()
    return [
        {field: frame.get(field) for field in CODE_FIELDS}
        for event in items("event")
        for error in event["exception"]["values"]
        for frame in error["stacktrace"]["frames"]
    ]


@pytest.mark.parametrize("stem", ["operations", "config", "apps", "tests"])
def test_an_ordinary_admin_path_changes_no_stack_frame(
    sentry_on: None, stem: str
) -> None:
    with override_settings(ADMIN_URL=f"{PRIVATE}/"):
        before = _frames_of_an_error_in_operations()
    with override_settings(ADMIN_URL=f"{stem}/"):
        after = _frames_of_an_error_in_operations()

    files = [(frame["filename"], frame["function"]) for frame in before]
    assert files.count(("apps/operations/dashboard.py", "ago")) == 1
    assert after == before


def test_an_ordinary_admin_path_changes_no_code_attribute(sentry_on: None) -> None:
    place = {
        "code.file.path": "/srv/apps/operations/views.py",
        "code.filepath": "apps/operations/views.py",
        "code.function.name": "apps.operations.views.show",
        "code.namespace": "apps.operations.views",
    }
    with override_settings(ADMIN_URL="operations/"):
        with sentry_sdk.start_span(name="/operations/login/") as span:
            for key, value in place.items():
                span.set_attribute(key, value)
        logger = logging.getLogger("apps.operations.made_up")
        logger.handle(
            logging.LogRecord(
                logger.name,
                logging.WARNING,
                "/srv/apps/operations/views.py",
                7,
                "Not Found: /operations/login/",
                (),
                None,
                func="show",
            )
        )
        sentry_sdk.get_client().flush()

    (sent,) = [span for payload in items("span") for span in payload["items"]]
    assert sent["name"] == "/[admin]/login/"
    assert {key: sent["attributes"][key]["value"] for key in place} == place
    (log,) = [log for payload in items("log") for log in payload["items"]]
    assert log["body"] == "Not Found: /[admin]/login/"
    assert (
        log["attributes"]["code.file.path"]["value"] == "/srv/apps/operations/views.py"
    )


def test_a_code_location_is_still_scrubbed(sentry_on: None) -> None:
    event: Any = {
        "exception": {
            "values": [
                {
                    "stacktrace": {
                        "frames": [{"filename": "/srv/robin@example.org/x.py"}]
                    }
                }
            ]
        }
    }
    sent: Any = open_sentry.before_send(event, {})

    (frame,) = sent["exception"]["values"][0]["stacktrace"]["frames"]
    assert "robin" not in frame["filename"]


# Text


@override_settings(ADMIN_URL=f"{PRIVATE}/")
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("at /staff-x7k2/login/", "at /[admin]/login/"),
        ("at /STAFF-X7K2/login/", "at /[admin]/login/"),
        ("at /staff-x7k2", "at /[admin]"),
        ("at staff-x7k2/login/", "at /[admin]/login/"),
        ("{'path': 'staff-x7k2'}", "{'path': '/[admin]'}"),
        ("next=%2Fstaff-x7k2%2Flogin%2F", "next=/[admin]%2Flogin%2F"),
        ("next=%2fSTAFF-x7k2%2flogin", "next=/[admin]%2flogin"),
        ("next=%252Fstaff-x7k2%252Flogin", "next=/[admin]%252Flogin"),
        ("q=%27staff-x7k2%2Flogin", "q=%27/[admin]%2Flogin"),
        (r"tried: ['staff\-x7k2/login/\Z']", r"tried: ['/[admin]/login/\Z']"),
        (r"tried: ['staff\\-x7k2/login/\\Z']", r"tried: ['/[admin]/login/\\Z']"),
        (r"two\nstaff-x7k2/login/", r"two\n/[admin]/login/"),
        ("at /staff-x7k20/login/", "at /staff-x7k20/login/"),
        ("at /staff-x7k2-b/login/", "at /staff-x7k2-b/login/"),
    ],
)
def test_text_names_no_admin_path_in_any_form(text: str, expected: str) -> None:
    assert scrub_text(text) == expected


@override_settings(ADMIN_URL="team/staff-x7k2/")
@pytest.mark.parametrize(
    "text",
    ["/team/staff-x7k2/x/", "%2Fteam%2Fstaff-x7k2%2Fx%2F", r"'team/staff\\-x7k2/x/'"],
)
def test_a_path_of_two_segments_goes_whole(text: str) -> None:
    sent = scrub_text(text)

    assert "[admin]" in sent
    assert "team" not in sent
    assert_unnamed(sent)


@pytest.mark.django_db
def test_the_error_of_a_wrong_reverse_names_no_admin_path(private_admin: None) -> None:
    with pytest.raises(NoReverseMatch) as caught:
        reverse("admin:login", args=(1, 2))

    text = str(caught.value)
    assert "x7k2/login/" in text
    for form in (text, repr(text), json.dumps(repr(text))):
        assert "/[admin]/login/" in scrub_text(form)
        assert_unnamed(scrub_text(form))


@override_settings(ADMIN_URL="admin/")
@pytest.mark.parametrize(
    "text",
    [
        "'admin' is not a registered namespace",
        "an admin left the organizer",
        "apps.admin.views",
        "badmin/x",
    ],
)
def test_an_ordinary_word_is_no_admin_path(text: str) -> None:
    assert scrub_text(text) == text


@override_settings(ADMIN_URL=f"{PRIVATE}/")
def test_a_path_where_long_text_is_cut_leaves_no_part() -> None:
    for length in range(len(PRIVATE) + 2):
        text = "x " * (MAX_TEXT // 2)
        sent = scrub_text(text[: MAX_TEXT - length] + f"/{PRIVATE}/login/")
        assert "/s" not in sent


@override_settings(ADMIN_URL=f"{PRIVATE}/")
@pytest.mark.parametrize("unit", ["/", "%25", "\\", "staff", "/staff\\\\", "%2F"])
def test_long_text_is_scrubbed_quickly(unit: str) -> None:
    started = time.monotonic()

    scrub_text(unit * (1_000_000 // len(unit)))

    assert time.monotonic() - started < 10


@override_settings(ADMIN_URL="me/")
def test_a_short_admin_path_hides_no_secret_path_from_its_own_rule() -> None:
    sent = scrub_text("/api/v1/me/link-requests/made-up-handle-123")

    assert "made-up-handle" not in sent


def test_an_event_while_settings_load_neither_raises_nor_loads_them_again(
    tmp_path: Path,
) -> None:
    (tmp_path / "early_settings.py").write_text(
        "import sentry_sdk\n"
        "from config.sentry import init_sentry, scrub_text\n"
        "init_sentry(dsn='http://key7q@127.0.0.1:9/1', environment='test',\n"
        "            release=None, traces_sample_rate=1.0, enable_logs=True)\n"
        "print('loading')\n"
        "print(scrub_text('at /staff-x7k2/'))\n"
        "print(sentry_sdk.capture_message('early') is not None)\n"
        "ADMIN_URL = 'staff-x7k2/'\n"
    )
    code = (
        "from django.conf import settings\n"
        "from config.sentry import scrub_text\n"
        "print(scrub_text('at /staff-x7k2/'), settings.configured)\n"
        "settings.ADMIN_URL\n"
        "print(scrub_text('at /staff-x7k2/'))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "early_settings",
            "PYTHONPATH": str(tmp_path),
        },
        cwd=Path(__file__).resolve().parent.parent.parent,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "at /staff-x7k2/ False",
        "loading",
        "at /staff-x7k2/",
        "True",
        "at /[admin]/",
    ]


# The envelope headers and the transport


def _header_sent(trace: object) -> Any:
    transport = sentry_sdk.get_client().transport
    assert transport is not None
    transport.capture_envelope(Envelope(headers={"event_id": "e1", "trace": trace}))
    headers = Captured.envelopes[-1].headers
    assert headers["event_id"] == "e1"
    return headers["trace"]


@override_settings(ADMIN_URL=f"{PRIVATE}/")
def test_only_the_transaction_of_an_envelope_header_changes(sentry_on: None) -> None:
    rest = {"public_key": "publickey7q", "trace_id": "a" * 32, "sample_rate": "0.05"}
    given = {**rest, "transaction": f"/{PRIVATE}/login/"}
    before = dict(given)

    assert _header_sent(given) == {**rest, "transaction": "/[admin]/login/"}
    # The SDK may still use the given one.
    assert given == before
    assert _header_sent(rest) == rest
    assert _header_sent("no mapping") == "no mapping"


def test_a_header_that_cannot_be_cleaned_loses_its_transaction(
    sentry_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    rest = {"public_key": "publickey7q", "trace_id": "a" * 32}

    assert _header_sent({**rest, "transaction": 7}) == rest

    def fails(text: str) -> str:
        raise LookupError("made-up")

    monkeypatch.setattr(open_sentry, "scrub_text", fails)
    assert _header_sent({**rest, "transaction": "/x/"}) == rest


class _Receiver(BaseHTTPRequestHandler):
    bodies: list[bytes]

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        self.bodies.append(body)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def received() -> Iterator[list[bytes]]:
    """What the client of ``init_sentry()``, unchanged, sends to a server."""
    bodies: list[bytes] = []
    handler = type("Receiver", (_Receiver,), {"bodies": bodies})
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    open_sentry.init_sentry(
        dsn=f"http://publickey7q@127.0.0.1:{server.server_port}/42",
        environment="test",
        release=None,
        traces_sample_rate=1.0,
        enable_logs=True,
    )
    yield bodies
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)
    server.shutdown()
    server.server_close()
    thread.join(timeout=10)


@pytest.mark.django_db
def test_the_real_transport_delivers_and_names_no_admin_path(
    received: list[bytes], private_admin: None, broken_admin: None
) -> None:
    assert isinstance(sentry_sdk.get_client().transport, HttpTransport)

    get(f"/{PRIVATE}/login/")
    sentry_sdk.get_client().flush(timeout=10)

    sent = b"\n".join(received).decode()
    for kind in ("event", "span", "log"):
        assert f'"type":"{kind}"' in sent
    headers = [json.loads(body.split(b"\n", 1)[0]) for body in received]
    names = [trace.get("transaction") for h in headers if (trace := h.get("trace"))]
    assert "/[admin]/login/" in names
    assert_unnamed(sent)
