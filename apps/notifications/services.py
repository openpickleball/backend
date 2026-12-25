"""In-app notifications (issue #369, ADR 0075).

``notify`` makes the notifications for one Account, one per match (or one
for a ready data export), next to the email that tells the Account the
same thing: the email's recipient code calls it, so a notification goes
to exactly the Accounts the email goes to, and also to a player who turned
the recorded match emails off (#303). ``queue_push`` then queues one
``send_push`` task with the row ids a callback or batch task made, after
commit.
"""

import logging
from collections.abc import Iterable, Sequence
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from kombu.exceptions import OperationalError

from apps.accounts.locks import hold_active_account
from apps.notifications.models import Notification, PushSubscription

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


_HANDLE_SALT = "apps.notifications.services.public_notification_id"
_HANDLE_LENGTH = 32


def public_notification_id(notification: Notification) -> str:
    """The handle the API names ``notification`` by: a keyed hash of its
    row id, so no row id leaves OPEN."""
    digest: str = salted_hmac(
        _HANDLE_SALT, str(notification.pk), algorithm="sha256"
    ).hexdigest()
    return digest[:_HANDLE_LENGTH]


def list_notifications(
    account: "_User", *, limit: int, offset: int
) -> tuple[list[Notification], int, int]:
    """A page of the Account's notifications, newest first, with how many
    it has and how many are unread."""
    own = Notification.objects.filter(account_id=account.pk)
    rows = list(
        own.select_related("match").order_by("-created_at", "-pk")[
            offset : offset + limit
        ]
    )
    return rows, own.count(), own.filter(read_at__isnull=True).count()


def mark_read(account: "_User", handle: str) -> bool:
    """Mark the Account's notification with this handle read; False when it
    has none. Marking it again changes nothing."""
    if len(handle) != _HANDLE_LENGTH:
        return False
    for notification in Notification.objects.filter(account_id=account.pk).only(
        "pk", "read_at"
    ):
        if constant_time_compare(public_notification_id(notification), handle):
            if notification.read_at is None:
                Notification.objects.filter(
                    pk=notification.pk, read_at__isnull=True
                ).update(read_at=timezone.now())
            return True
    return False


def mark_all_read(account: "_User") -> int:
    """Mark every unread notification of the Account read. Returns how many."""
    return Notification.objects.filter(
        account_id=account.pk, read_at__isnull=True
    ).update(read_at=timezone.now())


def sweep_notifications() -> None:
    """Delete notifications past ``NOTIFICATION_RETENTION_DAYS`` or beyond
    each Account's newest ``NOTIFICATIONS_PER_ACCOUNT``, and push
    subscriptions not registered again in ``PUSH_SUBSCRIPTION_UNUSED_DAYS``.

    Safe to run twice: each step deletes only what is past its limit.
    """
    now = timezone.now()
    Notification.objects.filter(
        created_at__lt=now - timedelta(days=settings.NOTIFICATION_RETENTION_DAYS)
    ).delete()
    crowded = (
        Notification.objects.values("account_id")
        .annotate(total=Count("pk"))
        .filter(total__gt=settings.NOTIFICATIONS_PER_ACCOUNT)
        .values_list("account_id", flat=True)
    )
    for account_id in list(crowded):
        _trim(account_id)
    PushSubscription.objects.filter(
        last_used_at__lt=now - timedelta(days=settings.PUSH_SUBSCRIPTION_UNUSED_DAYS)
    ).delete()


def delete_for_account(account_id: int) -> None:
    """Delete the Account's notifications and push subscriptions (Account
    deletion, ADR 0048). A kept Account row keeps neither."""
    Notification.objects.filter(account_id=account_id).delete()
    PushSubscription.objects.filter(account_id=account_id).delete()
