"""Each run of the push task counts what became of its push (#811, ADR 0165).
Counting never repeats, stops, or holds up a push. Made-up data only."""

from typing import Any
from unittest import mock

import pytest
from celery.exceptions import Retry, SoftTimeLimitExceeded
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.db import connection

from apps.accounts.tests.factories import UserFactory
from apps.notifications import push, tasks
from apps.notifications.models import PushSubscription
from apps.notifications.tests.push_service import FakePushService
from apps.notifications.vapid import b64url
from config import counters, delivery_counts, service_calls
from config.delivery_counts import PushEnd
from config.tests.broken_valkey import FAULTS, Fault, broken_valkey
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = 1_773_055_200.0

# What the push service answers, how the push ended, how often it was sent with
# its retry, and whether the subscription stays.
BRANCHES: list[Any] = [
    pytest.param(201, [PushEnd.SENT], True, id="sent"),
    pytest.param(503, [PushEnd.RETRIED, PushEnd.SENT], True, id="retried"),
    pytest.param(400, [PushEnd.FAILED], True, id="dropped"),
    pytest.param(410, [PushEnd.EXPIRED], False, id="gone"),
]


@pytest.fixture(autouse=True)
def _retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(tasks.deliver_push.app.conf, "task_eager_propagates", False)
    monkeypatch.setattr(delivery_counts, "_time", lambda: NOW)
    monkeypatch.setattr(service_calls, "is_on", lambda service: True)


@pytest.fixture
def subscription() -> PushSubscription:
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    return PushSubscription.objects.create(
        account=UserFactory.create(),
        endpoint="https://fcm.googleapis.com/fcm/send/made-up-quillfeather",
        endpoint_hash="a" * 64,
        p256dh=b64url(key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)),
        auth=b64url(b"made-up-auth-key"),
    )


def _args(subscription: PushSubscription) -> tuple[Any, ...]:
    return (subscription.pk, subscription.account_id, "match_recorded", "/")


def _counted() -> dict[str, int]:
    [found], _ = delivery_counts.read_counts([NOW])
    return found


@pytest.mark.parametrize(("answer", "ends", "stays"), BRANCHES)
def test_each_run_is_counted_once(
    subscription: PushSubscription,
    push_service: FakePushService,
    answer: int,
    ends: list[PushEnd],
    stays: bool,
) -> None:
    push_service.answers = [answer]

    tasks.deliver_push.delay(*_args(subscription))

    assert _counted() == {f"push:{end}": 1 for end in ends}
    assert PushSubscription.objects.exists() is stays


def test_a_push_out_of_retries_has_failed(
    subscription: PushSubscription, push_service: FakePushService
) -> None:
    push_service.answers = [503] * (push.MAX_RETRIES + 1)

    tasks.deliver_push.delay(*_args(subscription))

    assert _counted() == {"push:retried": push.MAX_RETRIES, "push:failed": 1}


def test_a_subscription_that_another_account_took_over_is_not_removed(
    subscription: PushSubscription,
    push_service: FakePushService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """So it is no expired one that OPEN removed."""
    other = UserFactory.create()
    args = _args(subscription)

    def post(*args: Any) -> Any:
        PushSubscription.objects.update(account=other)
        return push_service.post(*args)

    monkeypatch.setattr(push, "_post", post)
    push_service.answers = [410]

    tasks.deliver_push.delay(*args)

    assert PushSubscription.objects.exists()
    assert _counted() == {}


@pytest.mark.parametrize("why", ["off", "gone"])
def test_a_push_that_is_not_sent_counts_nothing(
    subscription: PushSubscription,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    why: str,
) -> None:
    args = _args(subscription)
    if why == "off":
        monkeypatch.setattr(tasks, "push_enabled", lambda: False)
    else:
        subscription.delete()

    tasks.deliver_push.delay(*args)

    assert counter_store.written == []


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize(("answer", "ends", "stays"), BRANCHES)
def test_od18_a_broken_valkey_never_repeats_stops_or_holds_up_a_push(
    subscription: PushSubscription,
    push_service: FakePushService,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    fault: Fault,
    answer: int,
    ends: list[PushEnd],
    stays: bool,
) -> None:
    push_service.answers = [answer]

    with broken_valkey(fault, settings, monkeypatch) as gave_up:
        result = tasks.deliver_push.delay(*_args(subscription))

    assert result.get() is None
    assert len(push_service.sent) == len(ends)
    assert PushSubscription.objects.exists() is stays
    # One write waited, for at most ``counters.WAIT_SECONDS``, and each later one
    # of the run was paused.
    assert len(gave_up) == 1


@pytest.mark.parametrize("wrong", [SoftTimeLimitExceeded, RuntimeError])
@pytest.mark.parametrize(("answer", "ends", "stays"), BRANCHES)
def test_od18_an_error_while_counting_changes_nothing(
    subscription: PushSubscription,
    push_service: FakePushService,
    monkeypatch: pytest.MonkeyPatch,
    wrong: type[Exception],
    answer: int,
    ends: list[PushEnd],
    stays: bool,
) -> None:
    def write(*args: Any, **kwargs: Any) -> None:
        raise wrong

    push_service.answers = [answer]
    monkeypatch.setattr(counters, "write", write)

    assert tasks.deliver_push.delay(*_args(subscription)).get() is None

    assert len(push_service.sent) == len(ends)
    assert PushSubscription.objects.exists() is stays


@pytest.mark.parametrize("fault", FAULTS)
def test_a_broken_valkey_asks_for_the_retry_once_with_its_countdown(
    subscription: PushSubscription,
    push_service: FakePushService,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    fault: Fault,
) -> None:
    push_service.answers = [503]
    monkeypatch.setattr(push, "retry_countdown", lambda retries, after: 42.0)
    retry = mock.Mock(return_value=Retry())
    monkeypatch.setattr(tasks.deliver_push, "retry", retry)

    with broken_valkey(fault, settings, monkeypatch), pytest.raises(Retry):
        tasks.deliver_push.run(*_args(subscription))

    retry.assert_called_once_with(countdown=42.0, max_retries=push.MAX_RETRIES)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("answer", "ends", "stays"), BRANCHES)
def test_a_push_is_counted_after_its_outcome_is_stored(
    subscription: PushSubscription,
    push_service: FakePushService,
    monkeypatch: pytest.MonkeyPatch,
    answer: int,
    ends: list[PushEnd],
    stays: bool,
) -> None:
    seen: list[tuple[PushEnd, bool]] = []

    def count(end: PushEnd) -> None:
        assert not connection.in_atomic_block
        seen.append((end, PushSubscription.objects.exists()))

    push_service.answers = [answer]
    monkeypatch.setattr(delivery_counts, "count_push", count)

    tasks.deliver_push.delay(*_args(subscription))

    assert seen == [(end, stays) for end in ends]
