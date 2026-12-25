"""Webhook event tasks (#85, #86, ADR 0135, ADR 0136), on the webhooks
queue.

``deliver_event`` makes one try to send one event (``apps.webhooks.delivery``).
Celery retries nothing: Postgres says when an event is due again. Arguments
are row ids only, and no task returns anything, so no payload, URL, or OPEN
Code reaches the broker or the worker log.
"""

from celery import shared_task

from apps.webhooks import delivery, outbox


@shared_task(
    name="apps.webhooks.tasks.deliver_event", soft_time_limit=60, time_limit=90
)
def deliver_event(event_id: int) -> None:
    """Make one try to send the event with this row id
    (``delivery.deliver``). Safe to run twice, and does nothing for an
    event that is not due, already ended, or gone.

    The limits are above the outbound client's own deadline with a slow
    name lookup, and far below the event's lease
    (``WEBHOOK_LEASE_SECONDS``)."""
    delivery.deliver(event_id)


@shared_task(
    name="apps.webhooks.tasks.send_due_events", soft_time_limit=45, time_limit=55
)
def send_due_events() -> None:
    """Each minute: queue ``deliver_event`` for every event that is due
    (``delivery.queue_due_events``). Safe to run twice: a second message
    for an event finds it claimed or sent."""
    delivery.queue_due_events()


@shared_task(
    name="apps.webhooks.tasks.sweep_events", soft_time_limit=240, time_limit=300
)
def sweep_events() -> None:
    """The daily retention sweep of webhook events."""
    outbox.sweep_events()
