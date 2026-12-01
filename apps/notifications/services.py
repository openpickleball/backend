"""In-app notifications (issue #369, ADR 0075).

``notify`` makes the notifications for one Account, one per match (or one
for a ready data export), next to the email that tells the Account the
same thing: the email's recipient code calls it, so a notification goes
to exactly the Accounts the email goes to. ``queue_push`` then queues one
``send_push`` task with the row ids a callback or batch task made, after
commit.
"""

import logging
from collections.abc import Iterable, Sequence
from functools import partial
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import transaction
from kombu.exceptions import OperationalError

from apps.accounts.locks import hold_active_account
from apps.notifications.models import Notification

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.exports.models import DataExport
    from apps.matches.models import Match

logger = logging.getLogger(__name__)


def notify(
    account: "_User",
    kind: str,
    *,
    matches: Iterable["Match"] = (),
    data_export: "DataExport | None" = None,
) -> list[int]:
    """Make ``account``'s notifications of ``kind``. Returns the new row ids.

    One per match in ``matches``, or one for ``data_export``. An inactive
    Account gets none (read under its share lock, the lock order of
    Account deletion). Then only the Account's newest
    ``NOTIFICATIONS_PER_ACCOUNT`` are kept.
    """
    with transaction.atomic():
        if not hold_active_account(account.pk):
            return []
        if data_export is not None:
            rows = [
                Notification(account_id=account.pk, kind=kind, data_export=data_export)
            ]
        else:
            rows = [
                Notification(account_id=account.pk, kind=kind, match=match)
                for match in matches
            ]
        made = Notification.objects.bulk_create(rows)
        _trim(account.pk)
    return [row.pk for row in made]


def _trim(account_id: int) -> None:
    """Delete the Account's notifications beyond its newest ones."""
    keep = settings.NOTIFICATIONS_PER_ACCOUNT
    beyond = Notification.objects.filter(account_id=account_id).order_by(
        "-created_at", "-pk"
    )[keep:]
    Notification.objects.filter(
        pk__in=list(beyond.values_list("pk", flat=True))
    ).delete()


def queue_push(notification_ids: Sequence[int]) -> None:
    """Queue one ``send_push`` task for ``notification_ids`` after commit.

    Outside a transaction (a notice callback, a batch task) it is queued
    at once. Row ids only go to the broker.
    """
    if not notification_ids:
        return
    transaction.on_commit(partial(_enqueue_push, list(notification_ids)))


def _enqueue_push(notification_ids: list[int]) -> None:
    """Queue the task. A broker error is logged by class only: the push is
    lost, and the in-app list still holds the notifications (ADR 0075)."""
    from apps.notifications.tasks import send_push

    try:
        send_push.delay(notification_ids)
    except (OperationalError, OSError) as exc:
        logger.error("Could not queue a push (%s).", type(exc).__name__)
