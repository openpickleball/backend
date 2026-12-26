"""The background tasks for the community charts (#722, #733, #735, ADR 0153).

They run on the ``ratings`` queue and are safe to run twice: a week or a
month that has a release never gets another.
"""

import logging
from collections.abc import Callable

from celery import Task, shared_task

from apps.insights import community

logger = logging.getLogger(__name__)


class CommunityReleaseFailed(Exception):
    """A community release failed in a worker, without the error's text.

    Holds only the error's class, so Celery's worker log never prints the
    original text, which can quote values.
    """

    def __init__(self, error_class: str) -> None:
        super().__init__(f"Community release failed ({error_class}).")
        self.error_class = error_class


def _release(task: "Task[..., None]", *releases: Callable[[], None]) -> None:
    """Run each of ``releases``, and hide the text of an error in a worker.

    An error in one does not stop the next, and the first one fails the task
    at the end. In a worker, each error is logged once with the error class,
    and replaced by a fixed-text ``CommunityReleaseFailed`` with no context. In
    eager mode (tests, local development) the original error propagates.
    The task is not retried: the next daily run tries again, and the last
    release stays until then (CS21).
    """
    errors: list[Exception] = []
    for release in releases:
        try:
            release()
        except Exception as exc:
            errors.append(exc)
            if not task.request.is_eager:
                logger.error("Community release task failed (%s).", type(exc).__name__)
    if not errors:
        return
    if task.request.is_eager:
        raise errors[0]
    raise CommunityReleaseFailed(type(errors[0]).__name__) from None


# The tasks take no arguments and return nothing, so no count passes through
# the broker or the worker log (CS22).


def _release_weekly_charts(self: "Task[..., None]") -> None:
    """Release this week's community charts, unless they are released. Then
    the prediction charts, when enough matches are new (ADR 0164).

    Each is its own transaction, and an error in one leaves the other.
    """
    _release(self, community.release_weekly_charts, community.release_prediction_charts)


def _release_monthly_charts(self: "Task[..., None]") -> None:
    """Release this month's community charts, unless they are released."""
    _release(self, community.release_monthly_charts)


# Named explicitly, so moving a function strands no queued message. The
# limits stay well under the broker's visibility timeout.
release_weekly_charts: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.insights.tasks.release_weekly_charts",
    soft_time_limit=240,
    time_limit=300,
)(_release_weekly_charts)
release_monthly_charts: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.insights.tasks.release_monthly_charts",
    soft_time_limit=240,
    time_limit=300,
)(_release_monthly_charts)
