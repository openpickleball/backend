"""Asking for a Webhook Test Event (#88, ADR 0138) over HTTP, at
/api/v1/partner/webhooks/{code}/test, and the partner's own machine as its
receiver. Made-up data only."""

import json
import logging
import re
import socket
import threading
from collections.abc import Callable, Iterator, Mapping
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings
from django.test import Client, override_settings
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.audit.models import AuditEvent
from apps.outbound_http import client as outbound
from apps.outbound_http.client import DestinationRefused
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.public_ids.codes import CodeType, generate
from apps.webhooks import delivery, services
from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
    WebhookEventType,
)
from apps.webhooks.tests.builders import endpoint_for
from apps.webhooks.tests.factories import URL_MARKER, access_token
from apps.webhooks.tests.receiver import FakeReceiver

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

# Read before the root conftest.py replaces them.
REAL_DESTINATION = services._public_destination
REAL_POST = delivery._post

pytestmark = pytest.mark.django_db

BASE = "/api/v1/partner/webhooks"
CONFIRMED = {"type": "match.confirmed"}
LOCAL_URL = f"http://host.docker.internal:9000/{URL_MARKER}"


@pytest.fixture
def sandbox() -> Iterator[None]:
    with override_settings(OPEN_SANDBOX=True, DEBUG=True):
        yield


in_a_sandbox = pytest.mark.usefixtures("sandbox")


@pytest.fixture
def application() -> PartnerApplication:
    return approved_application()


@pytest.fixture
def token(application: PartnerApplication) -> str:
    return access_token(application)


@pytest.fixture
def endpoint(application: PartnerApplication) -> WebhookEndpoint:
    return endpoint_for(application)


def _post(token: str | None, path: str, body: object) -> "Response":
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return Client().post(
        f"{BASE}{path}", json.dumps(body), "application/json", headers=headers
    )


def _send(token: str | None, code: str, body: object = CONFIRMED) -> "Response":
    return _post(token, f"/{code}/test", body)


def _documented_verify() -> Callable[[str, Mapping[str, str], bytes], Any]:
    page = settings.BASE_DIR / "docs" / "partners" / "webhooks.md"
    [code] = [
        block
        for block in re.findall(r"```python\n(.*?)```", page.read_text(), re.DOTALL)
        if "def verify(" in block
    ]
    namespace: dict[str, Any] = {}
    exec(code, namespace)  # noqa: S102 - runs this repository's own document
    verify: Callable[[str, Mapping[str, str], bytes], Any] = namespace["verify"]
    return verify


def _nothing_written() -> bool:
    return not WebhookEvent.objects.exists() and not WebhookDelivery.objects.exists()


# In a sandbox


@in_a_sandbox
@pytest.mark.parametrize("event_type", WebhookEventType)
def test_each_type_is_sent_signed_and_logged(
    event_type: WebhookEventType,
    token: str,
    endpoint: WebhookEndpoint,
    webhook_receiver: FakeReceiver,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        response = _send(token, endpoint.public_code, {"type": event_type})

    event = WebhookEvent.objects.get()
    assert response.status_code == 202
    body = response.json()
    assert body == {
        "id": str(event.event_id),
        "type": event_type,
        "created_at": event.payload["created_at"],
    }
    [sent] = webhook_receiver.requests
    assert sent.url == endpoint.url
    received = _documented_verify()(endpoint.secret, sent.headers, sent.body)
    assert received == event.payload
    assert (received["id"], received["type"]) == (body["id"], event_type)
    assert received["test"] is True
    assert event.status == WebhookEventStatus.DELIVERED
    logged = WebhookDelivery.objects.get()
    assert (logged.event_id, logged.attempt, logged.status_code) == (
        event.event_id,
        1,
        200,
    )


@in_a_sandbox
def test_a_read_only_application_without_links_may_ask(
    token: str, application: PartnerApplication, endpoint: WebhookEndpoint
) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(scope_set="read_only")

    answer = _send(token, endpoint.public_code)

    assert answer.status_code == 202


@in_a_sandbox
def test_it_changes_nothing_about_the_endpoint(
    token: str, endpoint: WebhookEndpoint
) -> None:
    before = WebhookEndpoint.objects.values().get()

    assert _send(token, endpoint.public_code).status_code == 202

    assert WebhookEndpoint.objects.values().get() == before
    assert not AuditEvent.objects.exists()


@in_a_sandbox
def test_an_endpoint_that_is_off_gets_a_409(
    token: str, endpoint: WebhookEndpoint
) -> None:
    WebhookEndpoint.objects.update(disabled_at=timezone.now())

    response = _send(token, endpoint.public_code)

    assert response.status_code == 409
    assert response.json()["code"] == "webhook_endpoint_off"
    assert _nothing_written()


@in_a_sandbox
def test_a_type_the_endpoint_did_not_ask_for_gets_a_409(
    token: str, application: PartnerApplication
) -> None:
    endpoint = endpoint_for(application, WebhookEventType.MATCH_DELETED)

    response = _send(token, endpoint.public_code)

    assert response.status_code == 409
    assert response.json()["code"] == "webhook_event_not_chosen"
    assert _nothing_written()


# Who may ask, and what with


@pytest.mark.parametrize("is_sandbox", [True, False])
@pytest.mark.parametrize("stranger", [True, False])
def test_outside_a_sandbox_every_code_is_unknown(
    is_sandbox: bool,
    stranger: bool,
    token: str,
    endpoint: WebhookEndpoint,
    webhook_receiver: FakeReceiver,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    """Whatever the application is, and with either setting off."""
    raw = access_token(approved_application()) if stranger else token
    # An application's own flag opens nothing.
    PartnerApplication.objects.update(is_sandbox=is_sandbox)
    codes = [
        endpoint.public_code,
        generate(CodeType.WEBHOOK_ENDPOINT),
        generate(CodeType.PLAYER),
        "not-a-code",
    ]
    off = [(False, True), (False, False)]
    # Settings refuse this one at startup. It answers the same anyway.
    off += [(True, False)]

    with django_capture_on_commit_callbacks(execute=True):
        answers = []
        for open_sandbox, debug in off:
            # Without OPEN_SANDBOX an is_sandbox application has no token.
            if is_sandbox and not open_sandbox:
                continue
            with override_settings(OPEN_SANDBOX=open_sandbox, DEBUG=debug):
                answers += [_send(raw, code) for code in codes]

    assert {answer.status_code for answer in answers} == {404}
    assert len({answer.content for answer in answers}) == 1
    assert answers[0].json()["code"] == "not_found"
    assert _nothing_written()
    assert webhook_receiver.requests == []


def test_the_404_is_the_same_in_and_outside_a_sandbox(
    token: str, endpoint: WebhookEndpoint
) -> None:
    outside = _send(token, endpoint.public_code)
    with override_settings(OPEN_SANDBOX=True, DEBUG=True):
        inside = _send(token, generate(CodeType.WEBHOOK_ENDPOINT))

    assert outside.status_code == inside.status_code == 404
    assert outside.content == inside.content


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({}, ("body.type", "missing")),
        ({"type": None}, ("body.type", "invalid_choice")),
        ({"type": "match.voided"}, ("body.type", "invalid_choice")),
        ({"type": ["match.confirmed"]}, ("body.type", "invalid_choice")),
        ({"type": 1}, ("body.type", "invalid_choice")),
    ],
)
@pytest.mark.parametrize("open_sandbox", [True, False])
def test_a_body_that_is_not_valid_says_nothing_about_the_code(
    body: object,
    error: tuple[str, str],
    open_sandbox: bool,
    token: str,
    endpoint: WebhookEndpoint,
) -> None:
    with override_settings(OPEN_SANDBOX=open_sandbox, DEBUG=open_sandbox):
        answers = [
            _send(token, code, body)
            for code in (endpoint.public_code, generate(CodeType.WEBHOOK_ENDPOINT))
        ]

    assert [answer.status_code for answer in answers] == [422, 422]
    assert answers[0].content == answers[1].content
    [item] = answers[0].json()["errors"]
    assert (item["field"], item["code"]) == error
    assert "match.voided" not in answers[0].content.decode()
    assert _nothing_written()


@in_a_sandbox
def test_no_token_is_a_401(endpoint: WebhookEndpoint) -> None:
    assert _send(None, endpoint.public_code).status_code == 401
    assert _nothing_written()


@in_a_sandbox
def test_it_counts_in_the_applications_request_limit(
    token: str, endpoint: WebhookEndpoint
) -> None:
    with override_settings(API_PARTNER_THROTTLE_PER_MINUTE=2):
        answers = [_send(token, endpoint.public_code) for _ in range(3)]

    assert [answer.status_code for answer in answers] == [202, 202, 429]
    assert WebhookEvent.objects.count() == 2


# The partner's own machine


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The real client behind both seams. Only the name lookup is made up:
    the address of each host a test names."""
    answers: dict[str, str] = {}

    def getaddrinfo(host: str, port: int, *args: object) -> list[Any]:
        if host not in answers:
            raise socket.gaierror(socket.EAI_NONAME, "made up")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (answers[host], port))]

    monkeypatch.setattr(services, "_public_destination", REAL_DESTINATION)
    monkeypatch.setattr(delivery, "_post", REAL_POST)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return answers


def _register(token: str, url: str) -> "Response":
    return _post(token, "", {"url": url, "events": WebhookEventType.values})


def test_the_local_url_is_taken_only_in_a_sandbox(
    token: str, lookups: dict[str, str]
) -> None:
    lookups["host.docker.internal"] = "172.17.0.1"

    with override_settings(OPEN_SANDBOX=True, DEBUG=True):
        taken = _register(token, LOCAL_URL)
    outside = _register(token, LOCAL_URL)

    assert taken.status_code == 201
    assert taken.json()["url"] == LOCAL_URL
    assert outside.status_code == 422
    assert outside.json()["errors"][0]["code"] == "webhook_url"


@in_a_sandbox
@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data",
        "https://169.254.169.254/latest/meta-data",
        "http://db:5432/",
        "http://cache:6379/",
        "https://host.docker.internal/",
        "https://host.docker.internal:9000/",
        "http://host.docker.internal/",
        "http://host.docker.internal:1023/",
        "http://host.docker.internal:9000/open#part",
        "http://localhost:9000/",
    ],
)
def test_no_other_local_url_is_taken(
    url: str, token: str, lookups: dict[str, str]
) -> None:
    lookups.update(dict.fromkeys(("host.docker.internal", "db", "cache"), "172.17.0.1"))

    refused = _register(token, url)

    assert refused.status_code == 422
    assert refused.json()["errors"][0]["message"] == services.INVALID_URL_MESSAGE
    assert not WebhookEndpoint.objects.exists()


def test_a_send_outside_a_sandbox_never_reaches_the_local_url(
    lookups: dict[str, str],
) -> None:
    lookups["host.docker.internal"] = "172.17.0.1"

    with pytest.raises(DestinationRefused):
        delivery._post(LOCAL_URL, {}, b"{}")


def test_a_test_event_arrives_at_a_receiver_on_this_machine(
    token: str,
    lookups: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    """The whole path with real HTTP. Only 127.0.0.1 is let through, since
    the address rule refuses it."""
    caplog.set_level(logging.DEBUG)
    got: list[tuple[str, Mapping[str, str], bytes]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers["content-length"])
            headers = {name.lower(): self.headers[name] for name in self.headers}
            got.append((self.path, headers, self.rfile.read(length)))
            self.send_response(204)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 5
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    lookups.update(
        dict.fromkeys(("host.docker.internal", "127.0.0.1", "localhost"), "127.0.0.1")
    )
    monkeypatch.setattr(outbound, "is_sandbox_receiver_address", lambda address: True)
    url = f"http://host.docker.internal:{server.server_port}/{URL_MARKER}"

    with override_settings(OPEN_SANDBOX=True, DEBUG=True):
        made = _register(token, url).json()
        with django_capture_on_commit_callbacks(execute=True):
            answer = _send(token, made["code"])
    thread.join(timeout=10)
    server.server_close()

    [(path, headers, body)] = got
    assert path == f"/{URL_MARKER}"
    assert headers["host"] == f"host.docker.internal:{server.server_port}"
    event = _documented_verify()(made["secret"], headers, body)
    assert event["id"] == answer.json()["id"]
    assert WebhookDelivery.objects.get().status_code == 204
    kept = answer.content.decode() + "".join(
        repr(vars(record)) for record in caplog.records
    )
    assert URL_MARKER not in kept
    assert made["secret"] not in kept


def test_only_webhooks_ask_for_the_exception() -> None:
    """Evidence checks and web push never reach the partner's machine, in a
    sandbox either."""
    apps = Path(settings.BASE_DIR) / "apps"
    askers = {
        path.relative_to(apps).parts[0]
        for path in apps.rglob("*.py")
        if "tests" not in path.parts and "allow_sandbox_receiver" in path.read_text()
    }

    assert askers == {"outbound_http", "webhooks"}
