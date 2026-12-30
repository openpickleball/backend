"""The readiness check waited up to 2 seconds for another process that stored
its release, and logged that as a failure (#817). Made-up data only."""

import logging
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from django.db import connection, transaction
from django.test import Client

from apps.operations import releases
from apps.operations.models import ReleaseKind, ReleaseMarker
from apps.operations.releases import report_release

READY_URL = "/api/v1/health/ready"
A = "a1" * 20


def _forget() -> None:
    """Empty what this process remembers, whatever it is called."""
    for name, value in vars(releases).items():
        private = name.startswith("_") and not name.startswith("__")
        if private and isinstance(value, dict | set):
            value.clear()


@pytest.fixture
def _new_process(settings: Any) -> Iterator[None]:
    _forget()
    yield
    _forget()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_new_process")
def test_a_held_lock_neither_delays_nor_fails_the_answer(
    settings: Any, caplog: pytest.LogCaptureFixture
) -> None:
    client = Client()
    settings.SENTRY_RELEASE = None
    # The first request also loads the addresses.
    assert client.get(READY_URL).status_code == 200
    settings.SENTRY_RELEASE = A
    answers: list[tuple[int, float]] = []

    def probe() -> None:
        try:
            started = time.monotonic()
            status = client.get(READY_URL).status_code
            answers.append((status, time.monotonic() - started))
        finally:
            connection.close()

    second = threading.Thread(target=probe)
    with caplog.at_level(logging.INFO), transaction.atomic():
        # The first process holds its lock until this transaction ends.
        report_release(ReleaseKind.WEB)
        _forget()
        second.start()
        second.join(timeout=20)

    [(status, seconds)] = answers
    assert status == 200
    assert "was not stored" not in caplog.text
    # The wait took 2 seconds.
    assert seconds < 1.5
    assert ReleaseMarker.objects.count() == 1
