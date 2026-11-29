"""The Operations page names the queues from settings (#141). Made-up data only.

The queue list is static (``settings.CELERY_TASK_QUEUES``), so building
the page's queue rows reads nothing from Celery's app at request time.
"""

import pytest

from config import operations
from config.celery import app as celery_app


def test_the_queue_names_come_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        @property
        def queues(self) -> object:
            raise RuntimeError("made-up error from the Celery app")

    monkeypatch.setattr(celery_app, "amqp", Broken())

    assert operations._queue_names() == ("default", "ratings", "email", "webhooks")
