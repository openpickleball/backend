"""The background task for the network stats (#580, ADR 0143).

It runs on the ``default`` queue and is safe to run twice.
"""

import logging

from celery import Task, shared_task

from apps.network import services

logger = logging.getLogger(__name__)


class NetworkSnapshotFailed(Exception):
    """A network snapshot refresh failed in a worker, without the error's text.

    Holds only the error's class, so Celery's worker log never prints the
    original text, which can quote values.
    """

    def __init__(self, error_class: str) -> None:
        super().__init__(f"Network snapshot refresh failed ({error_class}).")
        self.error_class = error_class


def _refresh_network_snapshot(self: "Task[..., None]") -> None:
    """Store the public network stats (#580, ADR 0143).

    Takes no arguments and returns nothing, so no count passes through the
    broker or the worker log.

    In a worker, any error is logged once with the error class, and
    replaced by a fixed-text ``NetworkSnapshotFailed`` with no context. In
    eager mode (tests, local development) the original error propagates.
    The task is not retried: the next beat run refreshes again, and the
    stored stats stay until then.
    """
    try:
        services.refresh_network_snapshot()
    except Exception as exc:
        if self.request.is_eager:
            raise
        error_class = type(exc).__name__
        logger.error("Network snapshot task failed (%s).", error_class)
        raise NetworkSnapshotFailed(error_class) from None


# Named explicitly, so moving the function strands no queued message. The
# limits stay well under the broker's visibility timeout.
refresh_network_snapshot: "Task[..., None]" = shared_task(
    bind=True,
    name="apps.network.tasks.refresh_network_snapshot",
    soft_time_limit=240,
    time_limit=300,
)(_refresh_network_snapshot)
