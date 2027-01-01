"""Every URL and path in a trace follows the rules of ``scrub_text`` (#956):
an address in one is filtered, plain or URL-encoded.

A real Sentry client sends to memory (``config/tests/sentry_client.py``).
Made-up addresses and hosts only.
"""

import http.client
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, cast
from urllib.parse import unquote

import pytest
import sentry_sdk
from sentry_sdk.types import Event

from config.sentry import _ENCODED_EMAIL, before_send_span, scrub_event, scrub_text
from config.tests.sentry_client import everything_sent, items
from config.tests.test_sentry_admin_path import get

NAME = "robin.quill"
ADDRESSES = [
    pytest.param(f"{NAME}@example.org", id="plain"),
    pytest.param(f"{NAME}%40example.org", id="encoded"),
    pytest.param(f"{NAME}%2540example.org", id="encoded-twice"),
    pytest.param(f"{NAME}%40example%2Eorg", id="encoded-dot"),
]
# Older and partial names of a URL. A span never keeps them.
OLD_NAMES = ("http.url", "http.target", "url", "url.query", "url.fragment")


def spans() -> list[dict[str, Any]]:
    return [span for payload in items("span") for span in payload["items"]]


def assert_unnamed() -> None:
    assert NAME not in unquote(unquote(everything_sent()))


def scrubbed_span(name: str, **attributes: Any) -> dict[str, Any]:
    span = {"name": name, "attributes": attributes}
    return cast(dict[str, Any], before_send_span(cast(Any, span), {}))


@pytest.fixture
def server() -> Iterator[int]:
    """A server on loopback that answers every GET. Yields its port."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever)
    thread.start()
    yield httpd.server_port
    httpd.shutdown()
    thread.join()
    httpd.server_close()


@pytest.mark.django_db
@pytest.mark.parametrize("address", ADDRESSES)
def test_a_traced_request_names_no_address_in_its_path(
    sentry_on: None, address: str
) -> None:
    assert get(f"/x/{address}/").startswith("404")

    (segment,) = [span for span in spans() if span["is_segment"]]
    assert "[Filtered]" in segment["name"]
    for key in ("url.path", "url.full", "sentry.segment.name"):
        assert "[Filtered]" in segment["attributes"][key]["value"]
    assert_unnamed()


@pytest.mark.parametrize("address", ADDRESSES)
def test_an_outgoing_request_names_no_address_and_no_ip_host(
    sentry_on: None, server: int, address: str
) -> None:
    # Its own scope, so the breadcrumb does not reach another test.
    with sentry_sdk.isolation_scope(), sentry_sdk.start_span(name="job"):
        connection = http.client.HTTPConnection("127.0.0.1", server)
        connection.request("GET", f"/x/{address}?to={address}")
        connection.getresponse().read()
        connection.close()
        sentry_sdk.capture_message("made-up event with the breadcrumb")
    sentry_sdk.get_client().flush()

    (span,) = [span for span in spans() if span["name"].startswith("GET")]
    assert span["name"] == f"GET http://[Filtered]:{server}"
    assert span["attributes"]["url.full"]["value"] == f"http://[Filtered]:{server}"
    (event,) = items("event")
    (crumb,) = [
        crumb
        for crumb in event["breadcrumbs"]["values"]
        if crumb.get("category") == "httplib"
    ]
    assert crumb["data"]["url.full"] == f"http://[Filtered]:{server}"
    assert_unnamed()


def test_an_outgoing_request_keeps_its_host_name() -> None:
    span = scrubbed_span(
        "GET https://push.example.org/made-up",
        **{"sentry.op": "http.client", "url.full": "https://push.example.org/made-up"},
    )

    assert span["name"] == "GET https://push.example.org"
    assert span["attributes"]["url.full"] == "https://push.example.org"


@pytest.mark.parametrize("key", ["url.path", "url.full"])
@pytest.mark.parametrize(
    "secret", ["203.0.113.77", "2001:db8::77", "token=madeup7q", "Bearer madeup7q"]
)
def test_a_url_attribute_follows_every_rule_of_scrub_text(
    key: str, secret: str
) -> None:
    given = f"/x/{secret}"
    if key == "url.full":
        given = f"https://api.example.org{given}"

    sent = scrubbed_span("made-up", **{key: given})["attributes"][key]

    assert sent == scrub_text(given)
    assert secret not in sent


@pytest.mark.parametrize("address", ADDRESSES)
def test_older_names_of_a_url_are_not_sent(address: str) -> None:
    span = scrubbed_span("made-up", **{key: f"/x/{address}" for key in OLD_NAMES})

    assert span["attributes"] == {}


@pytest.mark.parametrize("address", ADDRESSES)
def test_an_event_names_no_address_in_a_url(address: str) -> None:
    url = f"https://api.example.org/x/{address}"
    event = {
        "transaction": f"/x/{address}/",
        "request": {"url": url},
        "contexts": {"trace": {"data": dict.fromkeys(OLD_NAMES, url)}},
        "breadcrumbs": {"values": [{"message": url, "data": {"to": url}}]},
    }

    sent = str(scrub_event(cast(Event, event)))

    assert NAME not in unquote(unquote(sent))
    assert sent.count("[Filtered]") == 9


def test_the_names_that_group_a_trace_are_kept() -> None:
    route = "/api/v1/players/{code}"
    span = scrubbed_span(
        route,
        **{
            "http.route": route,
            "sentry.segment.name": route,
            "url.path": "/api/v1/players/search",
            "url.full": "https://api.example.org/api/v1/players/search?q=made-up",
        },
    )

    assert span == {
        "name": route,
        "attributes": {
            "http.route": route,
            "sentry.segment.name": route,
            "url.path": "/api/v1/players/search",
            "url.full": "https://api.example.org/api/v1/players/search",
        },
    }


@pytest.mark.parametrize(
    ("text", "sent"),
    [
        ("token=robin%40example.org:madeup7q", "token=[Filtered]"),
        ("code=robin%40example.org%3Amadeup7q", "code=[Filtered]"),
        ("{'password': 'p%40ss.word madeup7q'}", "{'password': [Filtered]}"),
        (
            "input_value='robin%40example.org madeup7q', input_type=str",
            "input_value=[Filtered], input_type=str",
        ),
        ("q%40api.token=madeup7q", "[Filtered]=[Filtered]"),
        ("x%40y.bearer madeup7q", "[Filtered] [Filtered]"),
    ],
)
def test_an_encoded_address_hides_no_secret_from_the_other_rules(
    text: str, sent: str
) -> None:
    assert scrub_text(text) == sent


@pytest.mark.parametrize("unit", ["%40", "%25", "a%40", "a%2540", "a%40b.", "a%2E"])
def test_the_pattern_of_an_encoded_address_takes_linear_time(unit: str) -> None:
    text = unit * (1_000_000 // len(unit))

    start = time.perf_counter()
    _ENCODED_EMAIL.sub("", text)

    assert time.perf_counter() - start < 10
