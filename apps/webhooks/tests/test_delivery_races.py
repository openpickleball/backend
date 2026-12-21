"""A webhook try while something else happens (#86, ADR 0136), in real
transactions on two connections. A receiver must never hold a row that a
match, a rating, or a deletion needs. Made-up data only."""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.webhooks import delivery, outbox, services, tasks
from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.tests.builders import (
    endpoint_for,
    make_due,
    match_event,
    rating_event,
)
from apps.webhooks.tests.receiver import Answer, FakeReceiver
from apps.webhooks.tests.resolver import uncounted

pytestmark = pytest.mark.django_db(transaction=True)

HOLD_SECONDS = 1.0
# How long ``_held_until_released`` waits for the test. Under the 20 seconds
# ``_Other.join`` allows.
RELEASE_LIMIT_SECONDS = 10.0


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the flush that ends a real transaction's
    test, so these tests record nothing."""
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    monkeypatch.setattr("apps.platform_links.services.record_event", lambda **kw: None)


class _Other:
    """Work on another connection, in a thread of its own."""

    def __init__(self, work: Callable[[], object]) -> None:
        self.errors: list[BaseException] = []
        self._work = work
        self._thread = threading.Thread(target=self._run)
        self._thread.start()

    def _run(self) -> None:
        try:
            self._work()
        except BaseException as error:
            self.errors.append(error)
        finally:
            connection.close()

    def join(self) -> None:
        self._thread.join(timeout=20)
        assert not self._thread.is_alive()
        assert self.errors == []


def _elsewhere(work: Callable[[], object]) -> None:
    """Run ``work`` on another connection, and wait for its end."""
    _Other(work).join()


def _held(work: Callable[[], object]) -> _Other:
    """Run ``work`` in a transaction on another connection that then holds
    its locks for ``HOLD_SECONDS``."""
    held = threading.Event()

    def hold() -> None:
        try:
            with transaction.atomic():
                work()
                held.set()
                time.sleep(HOLD_SECONDS)
        finally:
            held.set()

    other = _Other(hold)
    assert held.wait(timeout=10)
    return other


@contextmanager
def _held_until_released(work: Callable[[], object]) -> Iterator[None]:
    """Run ``work`` in a transaction on another connection that then holds
    its locks until the ``with`` block ends, even when the block raises.

    At the end it also checks that no call made in the block waited for
    those locks: such a call returns only after the hold gives up, at
    ``RELEASE_LIMIT_SECONDS``, so the release comes too late. No time is
    measured, so a slow machine does not fail the test (#146).
    """
    held = threading.Event()
    released = threading.Event()
    in_time: list[bool] = []

    def hold() -> None:
        try:
            with transaction.atomic():
                work()
                held.set()
                in_time.append(released.wait(timeout=RELEASE_LIMIT_SECONDS))
        finally:
            held.set()

    other = _Other(hold)
    assert held.wait(timeout=10)

    try:
        yield
    finally:
        released.set()
        other.join()
    assert in_time == [True], "The call waited for a lock that was held."


def test_no_transaction_and_no_lock_is_held_while_the_receiver_answers(
    webhook_receiver: FakeReceiver,
) -> None:
    event = rating_event()
    player_id = event.player_id
    assert player_id is not None

    def lock_everything() -> None:
        with transaction.atomic():
            for rows in (
                WebhookEndpoint.objects.all(),
                WebhookEvent.objects.all(),
                WebhookDelivery.objects.all(),
                Player.objects.filter(pk=player_id),
            ):
                assert len(rows.select_for_update(nowait=True)) == 1

    def during() -> Answer:
        assert connection.in_atomic_block is False
        _elsewhere(lock_everything)
        return 200

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.DELIVERED


def test_two_runs_at_once_send_one_request(webhook_receiver: FakeReceiver) -> None:
    """Both find the event due before either claims it."""
    event = match_event()
    both = threading.Barrier(2, timeout=10)
    real = delivery._hold_endpoint

    def together(endpoint_id: int) -> bool:
        both.wait()
        return real(endpoint_id)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(delivery, "_hold_endpoint", together)
        others = [_Other(lambda: tasks.deliver_event(event.pk)) for _ in range(2)]
        for other in others:
            other.join()

    assert len(webhook_receiver.requests) == 1
    assert WebhookDelivery.objects.count() == 1
    event.refresh_from_db()
    assert (event.status, event.attempts) == (WebhookEventStatus.DELIVERED, 1)


def test_a_claim_never_waits_for_a_row_another_transaction_holds(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()

    def hold_the_event() -> None:
        WebhookEvent.objects.select_for_update().get()

    def hold_the_endpoint() -> None:
        WebhookEndpoint.objects.select_for_update().get()

    for hold in (hold_the_event, hold_the_endpoint):
        with _held_until_released(hold):
            tasks.deliver_event(event.pk)
        assert webhook_receiver.requests == []

    event.refresh_from_db()
    assert (event.status, event.attempts) == (WebhookEventStatus.PENDING, 0)
    tasks.deliver_event(event.pk)
    assert len(webhook_receiver.requests) == 1


def _delete_endpoint(event: WebhookEvent) -> None:
    services.delete_endpoint(event.endpoint.application, event.endpoint.public_code)


def _delete_players_events(event: WebhookEvent) -> None:
    """What Account deletion does to the player's events."""
    assert event.player_id is not None
    with transaction.atomic():
        Player.objects.select_for_update().get(pk=event.player_id)
        outbox.delete_events_for_player(event.player_id)


@pytest.mark.parametrize("status", [200, 400, 500])
@pytest.mark.parametrize("delete", [_delete_endpoint, _delete_players_events])
def test_a_deletion_during_a_try_does_not_wait_and_leaves_nothing(
    delete: Callable[[WebhookEvent], None], status: int, webhook_receiver: FakeReceiver
) -> None:
    event = rating_event()

    def during() -> Answer:
        _elsewhere(lambda: delete(event))
        return status

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    assert not WebhookEvent.objects.exists()
    assert not WebhookDelivery.objects.exists()


@pytest.mark.parametrize("delete", [_delete_endpoint, _delete_players_events])
def test_a_deletion_that_runs_as_the_answer_is_stored_wins(
    delete: Callable[[WebhookEvent], None], webhook_receiver: FakeReceiver
) -> None:
    """The deletion holds its locks while the answer waits to be stored."""
    event = rating_event()
    running: list[_Other] = []

    def during() -> Answer:
        other = _held(lambda: delete(event))
        running.append(other)
        return 200

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    running[0].join()
    assert not WebhookEvent.objects.exists()
    assert not WebhookDelivery.objects.exists()


def test_a_secret_rotation_during_a_try_does_not_wait(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()

    def during() -> Answer:
        _elsewhere(
            lambda: services.rotate_secret(
                event.endpoint.application, event.endpoint.public_code
            )
        )
        return 500

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)
    make_due(event)
    tasks.deliver_event(event.pk)

    first, second = (
        sent.headers["webhook-signature"].split(" ")
        for sent in webhook_receiver.requests
    )
    assert (len(first), len(second)) == (1, 2)
    # The endpoint's failure and the rotation both stay.
    endpoint = WebhookEndpoint.objects.get()
    assert endpoint.previous_secret == event.endpoint.secret


def test_a_failure_stored_next_to_an_update_loses_neither(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()
    running: list[_Other] = []

    def during() -> Answer:
        other = _held(
            lambda: services.update_endpoint(
                event.endpoint.application,
                event.endpoint.public_code,
                url="https://hooks.example.com/fixed",
                before_lookup=uncounted,
            )
        )
        running.append(other)
        return 500

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    running[0].join()
    endpoint = WebhookEndpoint.objects.get()
    assert endpoint.url == "https://hooks.example.com/fixed"
    assert (endpoint.failures_in_a_row, endpoint.resting_until) == (0, None)


def test_the_expiry_run_skips_an_event_a_deletion_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tasks.deliver_event, "apply_async", lambda *a, **kw: None)
    endpoint = endpoint_for(approved_application())
    for _ in range(2):
        match_event(endpoint)
    WebhookEvent.objects.update(created_at=timezone.now() - timedelta(days=5))
    first = WebhookEvent.objects.earliest("pk")
    with _held_until_released(
        lambda: list(WebhookEvent.objects.select_for_update().filter(pk=first.pk))
    ):
        tasks.send_due_events()

    expired = WebhookEvent.objects.filter(status=WebhookEventStatus.EXPIRED)
    assert expired.count() == 1
    tasks.send_due_events()
    assert expired.count() == 2
