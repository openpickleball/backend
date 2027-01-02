"""Web push tasks (issue #369, ADR 0075), on the webhooks queue, and
the daily retention sweep, on the default queue.

``send_push`` takes the notification row ids one notice callback or
batch task made, groups them by Account (active Accounts only), and
queues one ``deliver_push`` per device of each Account (with that
Account's id), so a batch of 50
matches sends a device one push. ``deliver_push`` sends that push and
retries it alone, so a retry never sends to the other devices again.
Arguments are row ids and fixed strings only, and neither task returns
anything, so no endpoint, key, or personal data reaches the broker or
the worker log.
"""

import logging
from collections import defaultdict
from typing import TYPE_CHECKING

from celery import shared_task
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.notifications import push, services
from apps.notifications.models import Notification, PushSubscription
from apps.notifications.vapid import push_enabled
from config import delivery_counts
from config.delivery_counts import PushEnd

if TYPE_CHECKING:
    from celery import Task

logger = logging.getLogger(__name__)


# Both limits sit above the outbound client's 15-second deadline (plus
# name resolution) and far under the broker's one-hour visibility
# timeout.
@shared_task(
    name="apps.notifications.tasks.send_push",
    soft_time_limit=60,
    time_limit=90,
)
def send_push(notification_ids: list[int]) -> None:
    """Queue one push per device for each Account's new notifications."""
    if not push_enabled():
        return
    grouped: dict[int, list[Notification]] = defaultdict(list)
    for notification in (
        Notification.objects.filter(pk__in=notification_ids, account__is_active=True)
        .select_related("match")
        .order_by("pk")
    ):
        grouped[notification.account_id].append(notification)
    for account_id, notifications in grouped.items():
        payload = push.payload_for(notifications)
        for subscription_id in PushSubscription.objects.filter(
            account_id=account_id
        ).values_list("pk", flat=True):
            try:
                deliver_push.delay(
                    subscription_id, account_id, payload["kind"], payload["url"]
                )
            except (OperationalError, OSError) as exc:
                # That device's push is lost; the in-app list still holds
                # the notification. The other devices still get theirs.
                logger.error(
                    "Could not queue a push to subscription %s (%s).",
                    subscription_id,
                    type(exc).__name__,
                )


def _deliver_push(
    self: "Task[..., None]",
    subscription_id: int,
    account_id: int,
    kind: str,
    url: str,
) -> None:
    """Send one push to one device, retrying a failure that may pass.

    Sent only while the row still belongs to ``account_id``, whose
    notifications it carries, and that Account is active: the same
    browser registering for another Account takes the row over, maybe
    during a retry wait. A 404 or 410 deletes the subscription, only if
    it is still that Account's. Safe to run twice: a push is shown again
    at worst, and a gone subscription is skipped.

    Each branch counts how the push ended (#811) once nothing else is left to
    do but to ask for a retry.
    """
    if not push_enabled():
        return
    subscription = (
        PushSubscription.objects.filter(
            pk=subscription_id, account_id=account_id, account__is_active=True
        )
        .only("pk", "endpoint", "p256dh", "auth")
        .first()
    )
    if subscription is None:
        return
    attempt = push.deliver(subscription, {"kind": kind, "url": url}, now=timezone.now())
    if attempt.outcome == push.Outcome.SENT:
        logger.info(
            "Push sent to subscription %s (%s).", subscription_id, attempt.status
        )
        delivery_counts.count_push(PushEnd.SENT)
    elif attempt.outcome == push.Outcome.GONE:
        removed, _ = PushSubscription.objects.filter(
            pk=subscription_id, account_id=account_id
        ).delete()
        logger.info(
            "Push subscription %s is gone (%s); deleted.",
            subscription_id,
            attempt.status,
        )
        if removed:
            delivery_counts.count_push(PushEnd.EXPIRED)
    elif attempt.outcome == push.Outcome.RETRY and (
        self.request.retries < push.MAX_RETRIES
    ):
        logger.warning(
            "Push to subscription %s failed (%s); retrying.",
            subscription_id,
            attempt.status or attempt.reason,
        )
        delivery_counts.count_push(PushEnd.RETRIED)
        raise self.retry(
            countdown=push.retry_countdown(self.request.retries, attempt.retry_after),
            max_retries=push.MAX_RETRIES,
        )
    else:
        logger.warning(
            "Push to subscription %s dropped (%s).",
            subscription_id,
            attempt.status or attempt.reason,
        )
        delivery_counts.count_push(PushEnd.FAILED)


deliver_push: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.notifications.tasks.deliver_push",
    soft_time_limit=60,
    time_limit=90,
)(_deliver_push)


@shared_task(
    name="apps.notifications.tasks.sweep_notifications",
    soft_time_limit=240,
    time_limit=300,
)
def sweep_notifications() -> None:
    """The daily retention sweep of notifications and push subscriptions,
    on the default queue."""
    services.sweep_notifications()
