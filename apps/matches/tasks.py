"""Background tasks for matches.

Tasks here route to the ``default`` queue (CELERY_TASK_ROUTES has no
pattern for this module), except ``send_notice_digests``, routed to
``email`` by its name. Each is safe to run twice: tasks are
acknowledged late, so a crash redelivers them.
"""

import logging
import uuid
from dataclasses import asdict
from functools import partial
from time import monotonic

from celery import Task, shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from apps.matches import digest, notices, results_files, workflow
from apps.matches.models import BulkVoidRun

logger = logging.getLogger(__name__)


# Named explicitly: queued messages carry the name, so a rename or move
# must not strand them. Both limits stay well under the broker's one-hour
# visibility timeout.
@shared_task(
    name="apps.matches.tasks.expire_unconfirmed_matches",
    soft_time_limit=240,
    time_limit=300,
)
def expire_unconfirmed_matches() -> int:
    """Void pending matches past MATCH_CONFIRMATION_EXPIRY_DAYS (#26).

    Beat runs it daily. Takes no arguments and returns only the count, so
    no personal data passes through the broker or the worker log. Safe to
    run twice: a match already voided, or locked by another run, is
    skipped. A match that fails is logged by id and skipped, and the task
    then fails with ``ExpiryFailed`` so the failure is visible.
    """
    return workflow.expire_unconfirmed_matches()


@shared_task(
    name="apps.matches.tasks.expire_disputes_and_holds",
    soft_time_limit=240,
    time_limit=300,
)
def expire_disputes_and_holds() -> int:
    """Void unsettled disputes and possible duplicate holds (ADR 0034, #268).

    Beat runs it daily. A disputed match whose first open dispute is older
    than MATCH_DISPUTE_EXPIRY_DAYS is voided, and so is the newer match of
    a possible duplicate flag open for longer than MATCH_DUPLICATE_HOLD_DAYS
    whose earlier match is confirmed (never one held against a pending or
    disputed earlier match; a correction keeps its original's place in
    that order while its chain keeps the same teams and date). A player's
    dispute of an organizer's void that nobody settled within
    MATCH_DISPUTE_EXPIRY_DAYS closes, and the void stands (#586). Takes no
    arguments and returns only the count. Safe to run twice: a match
    already voided, or locked by another run, is skipped. A match that
    fails is logged by id and skipped, and the task then fails with
    ``ExpiryFailed`` so the failure is visible.
    """
    return workflow.expire_disputes_and_holds()


def _process_results_file(self: "Task[..., None]", results_file_id: int) -> None:
    """Process one uploaded CSV results file (#71).

    Takes the Results File's row id only and returns nothing, so no
    personal data passes through the broker or the worker log. Safe to run
    twice: a file no longer pending is skipped, and a row this file's batch
    already recorded is reported as recorded again.

    In a worker, any error (the soft time limit included) is logged once
    with the row id and the error class, and replaced by a fixed-text
    ``ResultsFileFailed`` with no context, so the worker log never holds
    the original text, which could quote the file. The file stays pending
    and the sweep queues it again. In eager mode (tests, local
    development) the original error propagates. The task is not retried.
    """
    try:
        results_files.process_results_file(results_file_id)
    except Exception as exc:
        if self.request.is_eager:
            raise
        error_class = type(exc).__name__
        logger.error(
            "Results file task failed for results file %s (%s).",
            results_file_id,
            error_class,
        )
        raise results_files.ResultsFileFailed(results_file_id, error_class) from None


# Named explicitly. A large file can take a while; both limits stay under
# the broker's one-hour visibility timeout, and the hard limit under the
# sweep's REQUEUE_AFTER. Typed like apps.ratings.tasks.
process_results_file: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.matches.tasks.process_results_file",
    soft_time_limit=1500,
    time_limit=1800,
)(_process_results_file)


@shared_task(
    name="apps.matches.tasks.sweep_results_files",
    soft_time_limit=240,
    time_limit=300,
)
def sweep_results_files() -> int:
    """Fail stale pending results files and queue lost ones again (#71).

    Beat runs it every 15 minutes. Takes no arguments and returns only the
    count queued. Safe to run twice: each file is re-checked under its
    own update.
    """
    return results_files.sweep_results_files()


@shared_task(
    name="apps.matches.tasks.send_batch_notices",
    soft_time_limit=600,
    time_limit=720,
)
def send_batch_notices(batch_id: int) -> int:
    """Queue the recorded match notices of one Submission Batch (#208).

    Takes the batch's row id only and returns only the count, so no
    personal data passes through the broker or the worker log. Each
    recipient's failure is logged by row id and error class and skipped.
    Not retried. A redelivery after a crash stores the same digest
    entries again, which stay one per Account, kind, and match (#37), but
    makes the notifications and pushes again (at least once).
    """
    return notices.send_batch_notices(batch_id)


@shared_task(
    name="apps.matches.tasks.send_release_notices",
    soft_time_limit=600,
    time_limit=720,
)
def send_release_notices(match_ids: list[int]) -> int:
    """Queue the recorded match notices for one bulk release's batched
    trial matches (#371).

    Takes the released matches' row ids only and returns only the count,
    so no personal data passes through the broker or the worker log. Not
    retried. A redelivery stores the same digest entries again, one per
    Account, kind, and match (#37), but makes the notifications and
    pushes again (at least once).
    """
    return notices.send_release_notices(match_ids)


@shared_task(
    name="apps.matches.tasks.send_bulk_void_notices",
    soft_time_limit=600,
    time_limit=720,
)
def send_bulk_void_notices(run_id: int) -> int:
    """Queue the void notices of one Organizer's bulk void run (#761).

    Takes the run's row id only and returns only the count, so no personal
    data passes through the broker or the worker log. Not retried. A
    redelivery stores the same digest entries again, one per Account,
    kind, and match (#37), but makes the notifications and pushes again
    (at least once).
    """
    return notices.send_bulk_void_notices(run_id)


# A bulk void run works in parts (#542, ADR 0125). Each part stops taking
# new matches after BULK_VOID_PART_SECONDS and queues the next part at the
# back of the queue. The worker runs one task at a time on every queue, so
# short parts let email, push, and rating tasks run between them. A run of
# any size still finishes. The time limits stay far under the broker's
# one-hour visibility timeout. The scope lock outlives the hard limit, so a
# part killed at its limit cannot leave a lock another part still trusts;
# it expires on its own.
BULK_VOID_PART_SECONDS = 60
BULK_VOID_SOFT_TIME_LIMIT = 240
BULK_VOID_TIME_LIMIT = 300
BULK_VOID_LOCK_SECONDS = BULK_VOID_TIME_LIMIT + 120
# How long a part waits before trying again when another part holds the
# scope's lock, and between tries after an unexpected error.
BULK_VOID_LOCK_WAIT_SECONDS = 60
BULK_VOID_MAX_RETRIES = 3


class BulkVoidFailed(Exception):
    """A part of a bulk void run failed in a worker.

    Fixed text: only the run's row id and the error's class, never the
    original error's text.
    """

    def __init__(self, run_id: int, error_class: str) -> None:
        super().__init__(f"Bulk void run {run_id} failed ({error_class}).")


def bulk_void_lock_key(run: BulkVoidRun) -> str:
    """The cache key that keeps two runs on one scope from overlapping:
    the batch (a moderator's run and an Organizer's share it), or the submitter (whatever its date), by row id. A
    revocation's run (#559) shares its application's key."""
    if run.submission_batch_id is not None:
        return f"matches:bulk_void:batch:{run.submission_batch_id}"
    if run.submitted_by_user_id is not None:
        return f"matches:bulk_void:user:{run.submitted_by_user_id}"
    return f"matches:bulk_void:application:{run.submitted_by_application_id}"


def _run_bulk_void(self: "Task[..., None]", run_id: int) -> None:
    """Run one part of the moderator bulk void run ``run_id`` (#542), of
    the run a revoked application's trial matches need (#559), or of an
    Organizer's void of its results file (#761).

    Takes the run's row id only and returns nothing, so no reason, name,
    or email passes through the broker or the worker log. Safe to run
    twice: a finished run changes nothing, and each match's progress is
    stored with its void under the run's row lock, so a part that stopped
    resumes where it stopped (``workflow.run_bulk_void``).

    Under the scope's lock (``bulk_void_lock_key``, taken with
    ``cache.add``): when another part holds it, this part is queued again
    after ``BULK_VOID_LOCK_WAIT_SECONDS``. A part that reaches
    ``BULK_VOID_PART_SECONDS``, or the soft time limit, queues the next
    part. Any other error is logged with the run id and the error class,
    and the part is tried again up to ``BULK_VOID_MAX_RETRIES`` times, then
    fails with a fixed-text ``BulkVoidFailed`` that carries no other
    error; the sweep queues the run again later. In eager mode (tests,
    local development) the original error propagates.
    """
    run = BulkVoidRun.objects.get(pk=run_id)
    if run.finished_at is not None:
        return
    key = bulk_void_lock_key(run)
    token = uuid.uuid4().hex
    if not cache.add(key, token, timeout=BULK_VOID_LOCK_SECONDS):
        # Waiting is progress: the sweep must not queue a second chain of
        # parts for a run that is only waiting on its scope's lock.
        BulkVoidRun.objects.filter(pk=run_id, finished_at__isnull=True).update(
            progressed_at=timezone.now()
        )
        _enqueue_bulk_void(run_id, countdown=BULK_VOID_LOCK_WAIT_SECONDS)
        return
    # Everything after the part runs outside the except block, so no
    # exception raised here carries the original error as its context
    # (Celery would log its text with the traceback).
    failure: Exception | None = None
    finished = False
    try:
        try:
            result = workflow.run_bulk_void(
                run_id, deadline=monotonic() + BULK_VOID_PART_SECONDS
            )
        except SoftTimeLimitExceeded:
            result = None
        finished = result is not None
    except Exception as exc:
        if self.request.is_eager:
            raise
        failure = exc
    finally:
        _release(key, token)
    if failure is not None:
        error_class = type(failure).__name__
        del failure
        logger.error("Bulk void run %s failed (%s).", run_id, error_class)
        if self.request.retries < BULK_VOID_MAX_RETRIES:
            raise self.retry(
                countdown=BULK_VOID_LOCK_WAIT_SECONDS,
                max_retries=BULK_VOID_MAX_RETRIES,
                exc=BulkVoidFailed(run_id, error_class),
            )
        raise BulkVoidFailed(run_id, error_class)
    if not finished:
        _enqueue_bulk_void(run_id)


def _release(key: str, token: str) -> None:
    """Release the scope lock if this part still holds it. A cache error
    is logged by class only: the lock then expires on its own."""
    try:
        if cache.get(key) == token:
            cache.delete(key)
    except Exception as exc:
        logger.warning("Bulk void lock release failed (%s).", type(exc).__name__)


# Named explicitly. Typed like process_results_file.
run_bulk_void: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.matches.tasks.run_bulk_void",
    soft_time_limit=BULK_VOID_SOFT_TIME_LIMIT,
    time_limit=BULK_VOID_TIME_LIMIT,
)(_run_bulk_void)


def _enqueue_bulk_void(run_id: int, *, countdown: int | None = None) -> None:
    """Queue a part of the run, after ``countdown`` seconds when given. A
    broker error is logged by run id and class only; the sweep
    (``sweep_bulk_void_runs``) queues the run again once it has stalled."""
    try:
        if countdown is None:
            run_bulk_void.delay(run_id)
        else:
            run_bulk_void.apply_async(args=(run_id,), countdown=countdown)
    except Exception as exc:
        logger.error(
            "Bulk void run %s could not be queued (%s).", run_id, type(exc).__name__
        )


def queue_bulk_void(run: BulkVoidRun) -> None:
    """Queue ``run_bulk_void`` for a stored run once the transaction
    commits; outside a transaction, at once."""
    transaction.on_commit(partial(_enqueue_bulk_void, run.pk))


@shared_task(
    name="apps.matches.tasks.sweep_bulk_void_runs",
    soft_time_limit=240,
    time_limit=300,
)
def sweep_bulk_void_runs() -> int:
    """Queue again every bulk void run that stalled (#542, ADR 0125).

    Beat runs it every 15 minutes. Takes no arguments and returns only the
    count queued. Safe to run twice: a stalled run is marked when it is
    queued, so the next sweep leaves it for
    ``workflow.BULK_VOID_STALLED_AFTER``, and a part that finds its run
    finished or its scope locked does nothing more.
    """
    run_ids = workflow.stalled_bulk_void_runs()
    for run_id in run_ids:
        _enqueue_bulk_void(run_id)
    return len(run_ids)


@shared_task(
    name="apps.matches.tasks.send_notice_digests",
    soft_time_limit=digest.SOFT_TIME_LIMIT,
    time_limit=digest.TIME_LIMIT,
)
def send_notice_digests() -> dict[str, int | bool]:
    """Send each Account one email for its waiting match notices (#37,
    ADR 0127).

    Beat runs it every hour, on the ``email`` queue. Takes no arguments
    and returns counts only (``sent``, ``deferred``, ``dropped``, and
    ``busy``), so no personal data passes through the broker or the
    worker log. Safe to run twice: one run at a time under a cache lock,
    and each Account's entries are deleted in the transaction that queues
    its email. Digests wait for the next UTC day once the day's digest
    share of the email budget is used. Not retried: the next hour's run
    picks up whatever is left.
    """
    return asdict(digest.send_notice_digests())
