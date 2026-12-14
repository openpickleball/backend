"""A claim must lock the endpoint ``FOR KEY SHARE`` and no stronger (#86).

A rating replay is one long transaction, and it holds each endpoint it
wrote an event to ``FOR KEY SHARE``. The claim's second read locked the
event and, by mistake, the endpoint ``FOR UPDATE`` with ``SKIP LOCKED``. So
while a replay ran, and while any other run held the same endpoint, the
claim found nothing and the event was not sent. Real transactions on two
connections, made-up data only.
"""

import threading

import pytest
from django.db import connection, transaction

from apps.webhooks import outbox, tasks
from apps.webhooks.models import WebhookEventStatus
from apps.webhooks.tests.builders import match_event
from apps.webhooks.tests.receiver import FakeReceiver

pytestmark = pytest.mark.django_db(transaction=True)


def test_an_event_is_sent_while_a_replay_holds_its_endpoint(
    webhook_receiver: FakeReceiver,
) -> None:
    event = match_event()
    held, done = threading.Event(), threading.Event()

    def replay() -> None:
        try:
            with transaction.atomic():
                outbox._hold_endpoints([event.endpoint_id])
                held.set()
                done.wait(timeout=10)
        finally:
            connection.close()

    thread = threading.Thread(target=replay)
    thread.start()
    try:
        assert held.wait(timeout=10)
        tasks.deliver_event(event.pk)
    finally:
        done.set()
        thread.join(timeout=10)

    event.refresh_from_db()
    assert len(webhook_receiver.requests) == 1
    assert event.status == WebhookEventStatus.DELIVERED
