"""A refused destination counts where OPEN would have sent or registered
something, and only once there (#816).

Reading a URL counted too, so each staff view of a verification request with
a refused website counted, and so did the fuzz target. Made-up data only.
"""

import socket
from datetime import UTC, datetime
from typing import Any

import pytest

from apps.clubs.verification_checks import website_domain
from apps.notifications import push, subscriptions
from apps.notifications.models import PushSubscription
from apps.notifications.tests.push_service import FakePushService
from apps.outbound_http import client as outbound
from apps.webhooks import services as webhooks
from config import security_counts
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.usefixtures("_outside_a_request")

PUBLIC = "93.184.215.14"
PUSH_URL = "https://fcm.googleapis.com/fcm/send/made-up-device"


@pytest.fixture
def _outside_a_request() -> None:
    security_counts.forget()


@pytest.fixture
def _real_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real client where the root conftest puts made-up lookups."""

    def webhook(url: str) -> outbound.Destination:
        return outbound.validate_destination(url, allow_sandbox_receiver=True)

    def post(url: str, headers: dict[str, str], body: bytes) -> Any:
        return outbound.request("POST", url, headers=headers, body=body)

    monkeypatch.setattr(webhooks, "_public_destination", webhook)
    monkeypatch.setattr(
        subscriptions, "_public_destination", outbound.validate_destination
    )
    monkeypatch.setattr(push, "_post", post)


def _resolve_to(monkeypatch: pytest.MonkeyPatch, address: str | None) -> None:
    """Every name has ``address``, or none."""

    def lookup(*args: Any, **kwargs: Any) -> list[Any]:
        if address is None:
            raise socket.gaierror
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


# Reading a URL


@pytest.mark.parametrize("url", ["http://example.org/", "https://a_b/", "https://[::1"])
def test_reading_a_url_counts_nothing(url: str, counter_store: CounterStore) -> None:
    with pytest.raises(outbound.DestinationRefused):
        outbound.validate_url(url)

    assert counter_store.refusals() == {}


@pytest.mark.parametrize("website", ["https://a_b/", "https://10.0.0.1/"])
def test_reading_the_domain_of_a_website_counts_nothing(
    website: str, counter_store: CounterStore
) -> None:
    assert website_domain(website) is None

    assert counter_store.refusals() == {}


def test_a_refusal_is_still_logged(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(outbound.DestinationRefused):
        outbound.validate_url("http://example.org/")

    assert caplog.messages == ["Outbound request refused: scheme."]


# Sending and registering

_CASES = [
    ("http://example.org/", PUBLIC, "scheme"),
    ("https://example.org/", "10.0.0.1", "address"),
    ("https://example.org/", None, "dns"),
]


@pytest.mark.parametrize(("url", "address", "reason"), _CASES)
def test_a_request_counts_once(
    url: str,
    address: str | None,
    reason: str,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, address)

    with pytest.raises(outbound.DestinationRefused):
        outbound.request("GET", url)

    assert counter_store.refusals() == {f"outbound:{reason}": 1}


@pytest.mark.parametrize(("url", "address", "reason"), _CASES)
def test_a_check_before_registration_counts_once(
    url: str,
    address: str | None,
    reason: str,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, address)

    with pytest.raises(outbound.DestinationRefused):
        outbound.validate_destination(url)

    assert counter_store.refusals() == {f"outbound:{reason}": 1}


@pytest.mark.usefixtures("_real_checks")
@pytest.mark.parametrize(("url", "address", "reason"), _CASES)
def test_a_webhook_url_counts_once(
    url: str,
    address: str | None,
    reason: str,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, address)

    with pytest.raises(webhooks.InvalidURL):
        webhooks._check_url(url, lambda: None)

    assert counter_store.refusals() == {f"outbound:{reason}": 1}


@pytest.mark.usefixtures("_real_checks")
@pytest.mark.parametrize(
    ("url", "address", "reason"),
    [
        (PUSH_URL.replace("https", "http"), PUBLIC, "scheme"),
        (PUSH_URL, "10.0.0.1", "address"),
        (PUSH_URL, None, "dns"),
    ],
)
def test_a_push_counts_once(
    url: str,
    address: str | None,
    reason: str,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, address)
    monkeypatch.setattr(push, "encrypt", lambda *args, **kwargs: b"made up")
    subscription = PushSubscription(endpoint=url, p256dh="made-up", auth="made-up")

    attempt = push.deliver(subscription, {}, now=datetime(2026, 3, 9, tzinfo=UTC))

    assert attempt.reason == reason
    assert attempt.outcome is (
        push.Outcome.RETRY if reason == "dns" else push.Outcome.DROPPED
    )
    assert counter_store.refusals() == {f"outbound:{reason}": 1}


def test_a_push_that_is_sent_counts_nothing(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakePushService()
    monkeypatch.setattr(push, "_post", fake.post)
    monkeypatch.setattr(push, "encrypt", lambda *args, **kwargs: b"made up")
    subscription = PushSubscription(endpoint=PUSH_URL, p256dh="made-up", auth="made-up")

    attempt = push.deliver(subscription, {}, now=datetime(2026, 3, 9, tzinfo=UTC))

    assert attempt.outcome is push.Outcome.SENT
    assert counter_store.refusals() == {}
