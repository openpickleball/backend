"""Tasks that send queued email (ADR 0016).

Both route to the ``email`` queue (``apps.emails.tasks.*`` in
CELERY_TASK_ROUTES). Each takes and returns only ids or counts, so no
address, subject, body, or key passes through the broker or the worker
log (ADR 0009). Nothing here logs a provider error's text, which can quote
the address. Both are safe to run twice: tasks are acknowledged late.
"""

import logging
import random
import smtplib
from collections import Counter
from datetime import datetime, timedelta

import requests
from anymail.exceptions import (
    AnymailAPIError,
    AnymailConfigurationError,
    AnymailError,
    AnymailRecipientsRefused,
)
from celery import Task, shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.emails import provider_limits
from apps.emails.groups import group_of
from apps.emails.models import QueuedEmail
from apps.emails.services import build_message
from config import delivery_counts, service_calls
from config.delivery_counts import EmailEnd
from config.service_calls import Result, Service

logger = logging.getLogger(__name__)

# A run that claimed a row holds it this long. Another run skips the row
# meanwhile, so two runs never send it at once. Longer than the send
# task's hard time limit.
LEASE = timedelta(minutes=10)
MAX_RETRIES = 5
# Every countdown stays below the broker's one-hour visibility timeout.
MAX_COUNTDOWN = 600
BASE_COUNTDOWN = 30
JITTER = 30
# The sweep deletes a row this old: allauth's keys have expired by then.
EXPIRY = timedelta(days=3)
# The sweep queues again a row that has waited this long with no send
# attempt, such as one whose task never reached the broker. It must stay
# well above LEASE + MAX_COUNTDOWN, so a row waiting for a retry is never
# taken for a stuck one.
STUCK_AFTER = timedelta(hours=1)
SWEEP_BATCH = 500


class EmailSendRetry(Exception):
    """A provider error worth retrying, without the provider's text.

    Celery logs a retry with the exception it is given, so the task passes
    this instead of the provider's error. Its one argument holds only the
    row's id, the template, the error's class, and the status code.
    """


class EmailSendFailed(Exception):
    """An unexpected error sending a queued email, without its text.

    The row stays, so the sweep retries it until it expires. Its one
    argument holds only the row's id and the error's class.
    """


def retry_countdown(retries: int) -> float:
    """Exponential backoff from 30 seconds with up to 30 seconds of jitter.

    Never more than 600 seconds.
    """
    base = BASE_COUNTDOWN * (1 << min(retries, 10))
    return min(MAX_COUNTDOWN, base + random.uniform(0, JITTER))  # noqa: S311 - retry jitter, not a secret


def _status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def _is_retryable(exc: BaseException) -> bool:
    """A network error, a timeout, a rate limit, or a server error."""
    if isinstance(exc, AnymailAPIError):
        status = _status(exc)
        return status is None or status == 429 or status >= 500
    return isinstance(exc, smtplib.SMTPException | OSError)


def _is_provider_error(exc: BaseException) -> bool:
    """An answer from the provider or the connection to it."""
    return isinstance(
        exc,
        AnymailError | AnymailConfigurationError | smtplib.SMTPException | OSError,
    )


def _result(failure: Exception | None) -> Result | None:
    """How the provider call went, for the Services tab (#820)."""
    match failure:
        case None:
            return Result.SUCCESS
        case AnymailRecipientsRefused():
            return Result.REFUSED
        case SoftTimeLimitExceeded():
            return Result.TIMEOUT
        case AnymailAPIError() if (status := _status(failure)) is not None:
            return service_calls.result_of_status(status, failed=True)
        # anymail's error is also the one of requests that it stands for. A
        # connect timeout is a connection error too, so timeouts come first.
        case requests.Timeout():
            return Result.TIMEOUT
        case requests.RequestException():
            return Result.NO_CONNECTION
    return None


def _claim(queued_email_id: int) -> QueuedEmail | None:
    """Take the row's lease, or return None if it is gone or held.

    The lease is committed before the send, so the provider is never
    called inside a transaction.
    """
    now = timezone.now()
    with transaction.atomic():
        row = (
            QueuedEmail.objects.select_for_update(skip_locked=True)
            .filter(pk=queued_email_id)
            .first()
        )
        if row is None:
            return None
        if row.last_attempt_at is not None and row.last_attempt_at > now - LEASE:
            return None
        row.last_attempt_at = now
        row.attempts += 1
        row.save(update_fields=["last_attempt_at", "attempts"])
    return row


def _release(row: QueuedEmail, countdown: float) -> None:
    """Hold the lease until the retry is due, then let it lapse.

    The attempt time is set so the lease ends exactly ``countdown``
    seconds from now: the retry, which runs no earlier than that, claims
    the row, and any other task for it that arrives during the wait (a
    sweep copy, or a message the broker redelivers) skips it, so a row
    has one retry chain. The sweep also skips the row, since its attempt
    time stays recent until well after the retry is due.
    """
    QueuedEmail.objects.filter(pk=row.pk).update(
        last_attempt_at=timezone.now() - LEASE + timedelta(seconds=countdown)
    )


# Named explicitly: queued messages carry the name, so a rename or move
# must not strand them. Both limits stay well under the broker's one-hour
# visibility timeout.
@shared_task(
    bind=True,
    name="apps.emails.tasks.send_queued_email",
    max_retries=MAX_RETRIES,
    soft_time_limit=60,
    time_limit=90,
)
def send_queued_email(self: "Task[[int], None]", queued_email_id: int) -> None:
    """Send one queued email by its row's id, then delete the row.

    A missing row (already sent, or deleted by the sweep) and a row another
    run holds are skipped. A network error, a timeout, a rate limit, or a
    server error is retried up to five times with backoff. After the last
    retry, or on any other provider error, one ERROR line (a WARNING when the
    provider's daily or monthly limit refused it) records the id, the template,
    the error's class, and the status code, and the row is deleted. Any other
    error keeps the row for the sweep and fails the task with
    ``EmailSendFailed``.
    """
    row = _claim(queued_email_id)
    if row is None:
        return
    # Everything after the send runs outside the except block, so no
    # exception raised here carries the provider's error as its context
    # (Celery would log its text with the traceback).
    failure: Exception | None = None
    message: EmailMessage | None = None
    began: float | None = None
    try:
        message = build_message(row)
        began = service_calls.clock()
        message.send(fail_silently=False)
    except Exception as exc:
        failure = exc
    # Without a start, the provider was never called.
    took = None if began is None else service_calls.clock() - began
    result = None if began is None else _result(failure)
    group = group_of(row.template)
    # Each branch counts the call and the email after the row says what became
    # of it, so nothing that goes wrong while counting can send it again. An
    # email that the sweep deleted meanwhile has counted there already. The look
    # at the provider's limits (#955) comes last for the same reason.
    if failure is None:
        removed, _ = row.delete()
        waited = (timezone.now() - row.created_at).total_seconds()
        service_calls.record_at_end(Service.EMAIL, result, took)
        if removed:
            delivery_counts.count_email(EmailEnd.SENT, group, waited=waited)
        provider_limits.note_send(message, failure)
        return
    error = type(failure).__name__
    status = _status(failure)
    if _is_retryable(failure) and self.request.retries < MAX_RETRIES:
        countdown = retry_countdown(self.request.retries)
        _release(row, countdown)
        service_calls.record_at_end(Service.EMAIL, result, took)
        delivery_counts.count_email(EmailEnd.RETRIED, group)
        provider_limits.note_send(message, failure)
        raise self.retry(
            exc=EmailSendRetry(
                f"queued email {row.pk} ({row.template}): {error}, status {status}"
            ),
            countdown=countdown,
        )
    if not _is_provider_error(failure):
        logger.error(
            "Queued email %s (%s) failed with %s; kept for the sweep.",
            row.pk,
            row.template,
            error,
        )
        service_calls.record_at_end(Service.EMAIL, result, took)
        delivery_counts.count_email(EmailEnd.RETRIED, group)
        provider_limits.note_send(message, failure)
        raise EmailSendFailed(f"queued email {row.pk}: {error}") from None
    # An ERROR line is a Sentry event. A used up limit has one of its own, so the
    # line of each email that it costs is a warning.
    refused = provider_limits.refused_limit(failure)
    logger.log(
        logging.ERROR if refused is None else logging.WARNING,
        "Queued email %s (%s) not sent: %s, status %s. Deleted.",
        row.pk,
        row.template,
        error,
        status,
    )
    removed, _ = row.delete()
    service_calls.record_at_end(Service.EMAIL, result, took)
    if removed:
        delivery_counts.count_email(EmailEnd.FAILED, group)
    provider_limits.note_send(message, failure)


def _requeue_stuck(now: datetime) -> int:
    """Queue again each row that waits with no recent attempt. Returns how many."""
    cutoff = now - STUCK_AFTER
    stuck = (
        QueuedEmail.objects.filter(created_at__lt=cutoff)
        .filter(Q(last_attempt_at__isnull=True) | Q(last_attempt_at__lt=cutoff))
        .order_by("pk")
    )
    requeued = 0
    last_id = 0
    while True:
        # Rows a send task holds are skipped, never marked: marking would
        # end that task's lease.
        with transaction.atomic():
            batch = list(
                stuck.filter(pk__gt=last_id)
                .select_for_update(skip_locked=True)
                .values_list("pk", flat=True)[:SWEEP_BATCH]
            )
            QueuedEmail.objects.filter(pk__in=batch).update(last_attempt_at=now - LEASE)
        if not batch:
            break
        for queued_email_id in batch:
            send_queued_email.delay(queued_email_id)
        requeued += len(batch)
        last_id = batch[-1]
    return requeued


@shared_task(
    name="apps.emails.tasks.sweep_queued_emails",
    soft_time_limit=120,
    time_limit=180,
)
def sweep_queued_emails() -> dict[str, int]:
    """Delete expired rows and queue stuck ones again.

    Beat runs it every 15 minutes. A row created more than three days ago
    is deleted, sent or not. A row older than an hour with no send attempt
    in the last hour is queued again by id, in batches. Each queued row's
    attempt time is set to one lease ago, as the send task's retry does:
    the queued task can claim it at once, and later sweeps skip it for
    most of an hour, so a worker that is down or behind does not collect
    one more task per row at every sweep. The deleted rows count as failed
    emails (#811), after everything else is done or has failed. Returns only the
    two counts.
    Safe to run twice: the send task skips a row another run holds, and
    does nothing for a row that is gone.
    """
    now = timezone.now()
    expired = QueuedEmail.objects.filter(created_at__lt=now - EXPIRY)
    with transaction.atomic():
        # The locks make the groups those of the rows that are deleted here.
        # They do not stop a send that is running. It still goes out, finds no
        # row to delete, and so does not count the email again.
        groups = Counter(
            group_of(template)
            for template in expired.select_for_update()
            .order_by("pk")
            .values_list("template", flat=True)
        )
        deleted, _ = expired.delete()
    try:
        requeued = _requeue_stuck(now)
    finally:
        # The rows are gone, so this is the only time that they can count.
        for group, number in groups.items():
            delivery_counts.count_email(EmailEnd.FAILED, group, number=number)
        delivery_counts.mark()
    return {"deleted": deleted, "requeued": requeued}
