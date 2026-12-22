"""The background task for the community charts (#722, ADR 0153).

It runs on the ``ratings`` queue and is safe to run twice: a week that has
a release never gets another.
"""

import logging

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


def _release_weekly_charts(self: "Task[..., None]") -> None:
    """Release this week's community charts, unless they are released.

    Takes no arguments and returns nothing, so no count passes through the
    broker or the worker log (CS22).

    In a worker, any error is logged once with the error class, and
    replaced by a fixed-text ``CommunityReleaseFailed`` with no context. In
    eager mode (tests, local development) the original error propagates.
    The task is not retried: the next daily run tries again, and the last
    release stays until then (CS21).
    """
    try:
        community.release_weekly_charts()
    except Exception as exc:
        if self.request.is_eager:
            raise
        error_class = type(exc).__name__
        logger.error("Community release task failed (%s).", error_class)
        raise CommunityReleaseFailed(error_class) from None


# Named explicitly, so moving the function strands no queued message. The
# limits stay well under the broker's visibility timeout.
release_weekly_charts: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.insights.tasks.release_weekly_charts",
    soft_time_limit=240,
    time_limit=300,
)(_release_weekly_charts)
