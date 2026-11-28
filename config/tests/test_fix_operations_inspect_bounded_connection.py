"""The worker inspection publishes only on its own bounded connection (#141).

Celery's ``inspect(connection=...)`` reads replies on that connection but
publishes the broadcast through the app's producer pool, whose connection
has no socket timeout and retries without limit. The Operations page's
inspection must publish and read only on the connection
``_broker_connection()`` gives it. Made-up data only.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from kombu import Connection

from config import operations
from config.celery import app as celery_app


def test_the_inspection_never_takes_a_producer_from_the_apps_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @contextmanager
    def refuse(*args: Any, **kwargs: Any) -> Iterator[Any]:
        raise AssertionError("published through the app's producer pool")
        yield  # pragma: no cover

    monkeypatch.setattr(celery_app.amqp.producer_pool, "acquire", refuse)
    monkeypatch.setattr(
        operations, "_broker_connection", lambda: Connection("memory://")
    )
    monkeypatch.setattr(operations, "INSPECT_TIMEOUT_SECONDS", 0.1)

    assert operations._consuming_queues() == frozenset()
