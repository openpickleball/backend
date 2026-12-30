"""The background tasks for operations samples (#804, ADR 0165).

Both run on the ``default`` queue and are safe to run twice.
"""

import logging
from collections.abc import Callable

from celery import Task, shared_task

from apps.operations import releases, services
from apps.operations.models import ReleaseKind

logger = logging.getLogger(__name__)


class OperationsTaskFailed(Exception):
    """An operations task failed in a worker, without the error's text.

    Holds only the error's class, so Celery's worker log never prints the
    original text, which can name hosts and values.
    """

    def __init__(self, error_class: str) -> None:
        super().__init__(f"Operations samples task failed ({error_class}).")
        self.error_class = error_class


def _run(task: "Task[..., None]", name: str, service: Callable[[], None]) -> None:
    """Run ``service``, replacing any error by a fixed-text one.

    In eager mode (tests, local development) the original error
    propagates. Neither task is retried: the next beat run takes over.
    """
    try:
        service()
    except Exception as exc:
        if task.request.is_eager:
            raise
        error_class = type(exc).__name__
        logger.error("Operations task %s failed (%s).", name, error_class)
        raise OperationsTaskFailed(error_class) from None


def _take_samples(self: "Task[..., None]") -> None:
    """Store one sample of each metric that is due (OD15), after the release
    this worker runs, if that changed (#817)."""

    def report_and_sample() -> None:
        releases.report_release(ReleaseKind.WORKER)
        services.take_samples()

    _run(self, "take_samples", report_and_sample)


# Named explicitly, so moving a function strands no queued message. The
# worker runs one task at a time, so the limits also bound how long
# everything else waits.
take_samples: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.operations.tasks.take_samples",
    soft_time_limit=80,
    time_limit=90,
)(_take_samples)


def _roll_up_samples(self: "Task[..., None]") -> None:
    """Turn finished days into daily rows and delete old rows (OD13)."""
    _run(self, "roll_up", services.roll_up)


roll_up_samples: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.operations.tasks.roll_up_samples",
    soft_time_limit=120,
    time_limit=150,
)(_roll_up_samples)
