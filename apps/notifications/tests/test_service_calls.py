"""Each push counts how the call to the push service went, as one group
(#820, ADR 0165). Made-up endpoints and keys only."""

from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.utils import timezone

from apps.notifications import push
from apps.notifications.models import PushSubscription
from apps.notifications.push import Attempt, Outcome
from apps.notifications.tests.push_service import FakePushService
from apps.notifications.vapid import b64url
from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    RefusalReason,
    ResponseTooLarge,
)
from config import counters, service_calls
from config.service_calls import Result, Service
from config.tests.counter_store import CounterStore

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-quillfeather"
NOW = 1_767_000_123.0

ANSWERS: list[Any] = [
    (201, Attempt(Outcome.SENT, status=201), Result.SUCCESS),
    (404, Attempt(Outcome.GONE, status=404), Result.SUCCESS),
    (410, Attempt(Outcome.GONE, status=410), Result.SUCCESS),
    (400, Attempt(Outcome.DROPPED, status=400), Result.REFUSED),
    (403, Attempt(Outcome.DROPPED, status=403), Result.REFUSED),
    (429, Attempt(Outcome.RETRY, status=429), Result.RATE_LIMITED),
    (503, Attempt(Outcome.RETRY, status=503), Result.SERVER_ERROR),
    (302, Attempt(Outcome.DROPPED, status=302), Result.SERVER_ERROR),
    (
        OutboundRequestFailed(FailureReason.TIMEOUT),
        Attempt(Outcome.RETRY, reason="timeout"),
        Result.TIMEOUT,
    ),
    (
        OutboundRequestFailed(FailureReason.CONNECTION),
        Attempt(Outcome.RETRY, reason="connection"),
        Result.NO_CONNECTION,
    ),
    (
        DestinationRefused(RefusalReason.DNS),
        Attempt(Outcome.RETRY, reason="dns"),
        Result.NO_CONNECTION,
    ),
    (
        DestinationRefused(RefusalReason.ADDRESS),
        Attempt(Outcome.DROPPED, reason="address"),
        None,
    ),
    (
        ResponseTooLarge(),
        Attempt(Outcome.DROPPED, reason="ResponseTooLarge"),
        Result.SERVER_ERROR,
    ),
    (ValueError(), Attempt(Outcome.DROPPED, reason="ValueError"), None),
]


@pytest.fixture(autouse=True)
def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service_calls, "_time", lambda: NOW)
    monkeypatch.setattr(service_calls, "is_on", lambda service: True)


@pytest.fixture
def subscription() -> PushSubscription:
    """Not stored: ``deliver`` reads its fields only."""
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    return PushSubscription(
        endpoint=ENDPOINT,
        p256dh=b64url(key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)),
        auth=b64url(b"made-up-auth-key"),
    )


def _deliver(subscription: PushSubscription) -> Attempt:
    return push.deliver(subscription, {"kind": "a", "url": "/"}, now=timezone.now())


def _counted() -> dict[str, int]:
    [counts], _ = service_calls.read_counts([NOW])
    return {name: n for name, n in counts.items() if "ms" not in name}


@pytest.mark.parametrize(("answer", "attempt", "result"), ANSWERS, ids=repr)
def test_each_answer_is_counted_once_and_changes_no_attempt(
    subscription: PushSubscription,
    push_service: FakePushService,
    answer: Any,
    attempt: Attempt,
    result: Result | None,
) -> None:
    push_service.answers = [answer]

    assert _deliver(subscription) == attempt
    assert _counted() == ({} if result is None else {f"push:{result}": 1})


@pytest.mark.parametrize("wrong", ["host", "key"])
def test_a_push_that_is_never_sent_is_not_counted(
    subscription: PushSubscription, push_service: FakePushService, wrong: str
) -> None:
    if wrong == "host":
        subscription.endpoint = "https://push.example.org/made-up"
    else:
        subscription.p256dh = "bWFkZS11cA"

    assert _deliver(subscription).outcome is Outcome.DROPPED
    assert push_service.sent == []
    assert _counted() == {}


@pytest.mark.parametrize("broken", ["limit", "error", "valkey"])
@pytest.mark.parametrize(("answer", "attempt", "result"), ANSWERS, ids=repr)
def test_od18_broken_counters_change_no_attempt(
    subscription: PushSubscription,
    push_service: FakePushService,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    answer: Any,
    attempt: Attempt,
    result: Result | None,
    broken: str,
) -> None:
    """A task's time limit that comes while counting must not cost a retry."""

    def write(*args: Any, **kwargs: Any) -> None:
        raise SoftTimeLimitExceeded if broken == "limit" else RuntimeError

    if broken == "valkey":
        counter_store.error = ConnectionError("made up")
    else:
        monkeypatch.setattr(counters, "write", write)
    push_service.answers = [answer]

    assert _deliver(subscription) == attempt


def test_the_time_limit_of_the_task_still_ends_a_push(
    subscription: PushSubscription, push_service: FakePushService
) -> None:
    push_service.answers = [SoftTimeLimitExceeded()]

    with pytest.raises(SoftTimeLimitExceeded):
        _deliver(subscription)

    # The push service held the call until then.
    assert _counted() == {"push:timeout": 1}


def test_only_the_call_is_timed(
    subscription: PushSubscription, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    took: list[Any] = []
    real_encrypt, real_post = push.encrypt, push._post

    def encrypt(*args: Any, **kwargs: Any) -> bytes:
        now[0] += 100
        return real_encrypt(*args, **kwargs)

    def post(*args: Any) -> Any:
        now[0] += 2
        return real_post(*args)

    monkeypatch.setattr(service_calls, "clock", lambda: now[0])
    monkeypatch.setattr(push, "encrypt", encrypt)
    monkeypatch.setattr(push, "_post", post)
    monkeypatch.setattr(service_calls, "record", lambda *args: took.append(args))

    _deliver(subscription)

    assert took == [(Service.PUSH, Result.SUCCESS, 2.0)]
