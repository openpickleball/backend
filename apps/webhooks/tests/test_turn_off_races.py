"""OPEN turns an endpoint off while something else happens (#87, ADR 0137),
in real transactions on two connections. Made-up data only."""

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction
from apps.emails import tasks as email_tasks
from apps.emails.models import QueuedEmail
from apps.partners.models import PartnerApplication
from apps.webhooks import delivery, services, tasks
from apps.webhooks.models import WebhookEndpoint, WebhookEvent, WebhookEventStatus
from apps.webhooks.tests.builders import failing_event, match_event
from apps.webhooks.tests.receiver import Answer, FakeReceiver
from apps.webhooks.tests.resolver import uncounted
from apps.webhooks.tests.test_delivery_races import (
    HOLD_SECONDS,
    _elsewhere,
    _held,
    _Other,
)

pytestmark = pytest.mark.django_db(transaction=True)

OWNER = "made-up-owner@example.org"


@pytest.fixture(autouse=True)
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[AuditAction]:
    """The Audit Events that would be written. The audit table refuses the
    flush that ends a real transaction's test, so none is stored, but the
    lock its foreign key takes on the application is."""
    actions: list[AuditAction] = []

    def record(*, action: AuditAction, **kwargs: Any) -> None:
        actions.append(action)
        application = kwargs.get("actor_application")
        if application is not None:
            table = connection.ops.quote_name(PartnerApplication._meta.db_table)
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT 1 FROM {table} WHERE id = %s FOR KEY SHARE",  # noqa: S608 - table name from the model, id is a parameter
                    [application.pk],
                )

    monkeypatch.setattr(services, "record_event", record)
    return actions


@pytest.fixture(autouse=True)
def published(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The rows whose send task was queued. None is sent, so each row
    stays."""
    rows: list[int] = []
    monkeypatch.setattr(email_tasks.send_queued_email, "delay", rows.append)
    return rows


@pytest.fixture
def event(webhook_receiver: FakeReceiver) -> WebhookEvent:
    """The event whose next try turns its endpoint off."""
    webhook_receiver.otherwise = 404
    event = failing_event(lost=5)
    PartnerApplication.objects.update(user=UserFactory.create(email=OWNER))
    return event


def _endpoint() -> WebhookEndpoint:
    return WebhookEndpoint.objects.get()


def _update(event: WebhookEvent, **changes: Any) -> None:
    services.update_endpoint(
        event.endpoint.application,
        event.endpoint.public_code,
        before_lookup=uncounted,
        **changes,
    )


def test_two_tries_that_fail_at_once_turn_it_off_once(
    event: WebhookEvent,
    webhook_receiver: FakeReceiver,
    recorded: list[AuditAction],
    published: list[int],
) -> None:
    others = [event, match_event(event.endpoint), match_event(event.endpoint)]
    together = threading.Barrier(len(others), timeout=10)

    def during() -> Answer:
        together.wait()
        return 404

    webhook_receiver.otherwise = during
    runs = [_Other(partial(tasks.deliver_event, one.pk)) for one in others]
    for run in runs:
        run.join()

    assert len(webhook_receiver.requests) == 3
    assert _endpoint().is_off_by_open
    assert recorded == [AuditAction.WEBHOOK_DISABLE]
    (row,) = QueuedEmail.objects.all()
    assert row.to == OWNER
    assert published == [row.pk]


def _turn_on_again(event: WebhookEvent) -> None:
    _update(event, active=False)
    _update(event, active=True)


def _give_a_new_url(event: WebhookEvent) -> None:
    _update(event, url="https://hooks.example.com/fixed")


def _turn_off(event: WebhookEvent) -> None:
    _update(event, active=False)


def _delete(event: WebhookEvent) -> None:
    services.delete_endpoint(event.endpoint.application, event.endpoint.public_code)


CHANGES = [_turn_on_again, _give_a_new_url, _turn_off, _delete]


@pytest.mark.parametrize("change", CHANGES)
def test_an_answer_from_before_a_partners_change_turns_nothing_off(
    change: Callable[[WebhookEvent], None],
    event: WebhookEvent,
    webhook_receiver: FakeReceiver,
    recorded: list[AuditAction],
) -> None:
    def during() -> Answer:
        _elsewhere(lambda: change(event))
        return 404

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    assert AuditAction.WEBHOOK_DISABLE not in recorded
    assert not QueuedEmail.objects.exists()
    assert not WebhookEndpoint.objects.filter(disabled_by_open=True).exists()
    assert WebhookEndpoint.objects.filter(disabled_at__isnull=False).exists() is (
        change is _turn_off
    )
    if change is _give_a_new_url:
        # The old URL's failure says nothing about the new one.
        assert _endpoint().failing_since is None
    if change is _turn_on_again:
        # The late failure counts as the first of a fresh 72 hours.
        endpoint = _endpoint()
        assert endpoint.is_active
        assert endpoint.failing_since is not None
        assert timezone.now() - endpoint.failing_since < timedelta(minutes=1)


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_that_holds_its_locks_as_the_answer_is_stored_wins(
    change: Callable[[WebhookEvent], None],
    event: WebhookEvent,
    webhook_receiver: FakeReceiver,
    recorded: list[AuditAction],
) -> None:
    running: list[_Other] = []

    def during() -> Answer:
        running.append(_held(lambda: change(event)))
        return 404

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    running[0].join()
    assert AuditAction.WEBHOOK_DISABLE not in recorded
    assert not QueuedEmail.objects.exists()


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_that_waits_for_the_turn_off_does_not_deadlock(
    change: Callable[[WebhookEvent], None],
    event: WebhookEvent,
    recorded: list[AuditAction],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The change holds the application and waits for the endpoint, which
    the turn off holds. Both must end, one after the other."""
    running: list[_Other] = []
    real = services.turn_off_failing

    def slowly(endpoint: WebhookEndpoint, **kwargs: Any) -> None:
        running.append(_Other(lambda: change(event)))
        _wait_for_a_blocked_connection()
        real(endpoint, **kwargs)

    monkeypatch.setattr(delivery, "turn_off_failing", slowly)
    tasks.deliver_event(event.pk)

    running[0].join()
    assert recorded.count(AuditAction.WEBHOOK_DISABLE) == 1
    assert QueuedEmail.objects.count() == 1
    stored = WebhookEndpoint.objects.first()
    if change is _turn_on_again:
        assert stored is not None
        assert stored.is_active
        assert stored.failing_since is None
    elif change is _delete:
        assert stored is None
    else:
        # The partner's turn off changes nothing: it was off by then.
        assert stored is not None
        assert stored.is_off_by_open


def _wait_for_a_blocked_connection() -> None:
    """Until another connection waits for a lock."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            # Postgres keeps the first answer for the whole transaction.
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            if cursor.fetchone()[0]:
                return
        time.sleep(0.02)
    raise AssertionError("No connection waits for a lock.")


@pytest.mark.parametrize("held", ["account", "application"])
def test_the_turn_off_waits_for_no_account_and_no_application(
    held: str, event: WebhookEvent, webhook_receiver: FakeReceiver
) -> None:
    """Account deletion holds both ``FOR UPDATE`` and then waits for the
    events, one of which the record holds. Waiting for it here would be a
    deadlock."""
    rows = {
        "account": get_user_model().objects.filter(email=OWNER),
        "application": PartnerApplication.objects.all(),
    }[held]
    running: list[_Other] = []
    started: list[float] = []

    def during() -> Answer:
        running.append(_held(lambda: list(rows.select_for_update())))
        started.append(time.monotonic())
        return 404

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    assert time.monotonic() - started[0] < HOLD_SECONDS / 2
    assert _endpoint().is_off_by_open
    assert QueuedEmail.objects.count() == 1
    running[0].join()


def test_a_broker_outage_keeps_the_email_and_the_sweep_queues_it(
    event: WebhookEvent, published: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(row_id: int) -> None:
        raise OperationalError("made up")

    with monkeypatch.context() as outage:
        outage.setattr(email_tasks.send_queued_email, "delay", down)
        tasks.deliver_event(event.pk)

    assert _endpoint().is_off_by_open
    row = QueuedEmail.objects.get()
    assert published == []
    QueuedEmail.objects.update(created_at=timezone.now() - timedelta(hours=2))

    email_tasks.sweep_queued_emails()

    assert published == [row.pk]


def test_a_worker_killed_before_the_commit_leaves_neither(
    event: WebhookEvent, published: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Killed(BaseException):
        pass

    real = services.turn_off_failing

    def killed(endpoint: WebhookEndpoint, **kwargs: Any) -> None:
        real(endpoint, **kwargs)
        assert QueuedEmail.objects.exists()
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(delivery, "turn_off_failing", killed)
        with pytest.raises(Killed):
            tasks.deliver_event(event.pk)

    assert _endpoint().is_active
    assert not QueuedEmail.objects.exists()
    assert published == []

    # The lease ends, and the next try turns it off.
    WebhookEvent.objects.filter(pk=event.pk).update(
        next_attempt_at=timezone.now() - timedelta(seconds=1)
    )
    tasks.deliver_event(event.pk)

    assert _endpoint().is_off_by_open
    assert QueuedEmail.objects.count() == 1
    event.refresh_from_db()
    assert event.status == WebhookEventStatus.FAILED
