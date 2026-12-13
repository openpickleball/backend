"""Webhook event tasks (#85, ADR 0135), on the webhooks queue.

OPEN does not send events yet: ``deliver_event`` checks one event again
and drops it, or the match it names, when its application may no longer
have it. #86 adds the
signed request, its retries, and queuing an event a broker outage left
behind. Arguments are row ids only, and neither task returns anything, so
no payload, URL, or OPEN Code reaches the broker or the worker log.
"""

from celery import shared_task

from apps.webhooks import outbox


@shared_task(
    name="apps.webhooks.tasks.deliver_event", soft_time_limit=60, time_limit=90
)
def deliver_event(event_id: int) -> None:
    """Check the event again (``outbox.recheck_event``): delete it if its
    application may no longer have it, and take out a match it may no
    longer read. Safe to run twice, and does nothing for an event already
    gone."""
    outbox.recheck_event(event_id)


@shared_task(
    name="apps.webhooks.tasks.sweep_events", soft_time_limit=240, time_limit=300
)
def sweep_events() -> None:
    """The daily retention sweep of webhook events."""
    outbox.sweep_events()
