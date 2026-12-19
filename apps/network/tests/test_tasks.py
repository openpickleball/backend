"""The network snapshot task and its beat entry (#580, ADR 0143).

The task returns nothing, so no count reaches the worker log. In a worker
an error is logged by class once and replaced by a fixed-text
``NetworkSnapshotFailed``; in eager mode the original error propagates.
Made-up data only.
"""

import logging
from typing import Any

import pytest
from celery.schedules import crontab
from django.conf import settings

from apps.network import services, tasks
from apps.network.models import NetworkSnapshot
from apps.network.tasks import NetworkSnapshotFailed
from config.celery import app as celery_app

TASK_NAME = "apps.network.tasks.refresh_network_snapshot"
SECRET = "made-up secret detail"


class MadeUpError(Exception):
    pass


def _fail() -> None:
    raise MadeUpError(SECRET)


def _run(*, is_eager: bool) -> Any:
    task = tasks.refresh_network_snapshot
    task.push_request(is_eager=is_eager)
    try:
        return task.run()
    finally:
        task.pop_request()


def test_the_task_has_its_name_queue_and_limits() -> None:
    task = tasks.refresh_network_snapshot
    assert task.name == TASK_NAME
    assert celery_app.amqp.router.route({}, TASK_NAME)["queue"].name == "default"
    assert (task.soft_time_limit, task.time_limit) == (240, 300)


def test_the_beat_entry_runs_every_15_minutes() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["refresh-network-snapshot"]
    assert entry["task"] == TASK_NAME
    assert entry["schedule"] == crontab(minute="10-59/15")
    assert entry["options"] == {"expire_seconds": 900}


@pytest.mark.django_db
def test_the_task_stores_the_snapshot_and_returns_nothing() -> None:
    assert tasks.refresh_network_snapshot.delay().get() is None
    assert NetworkSnapshot.objects.count() == 1


def test_a_worker_failure_raises_fixed_text_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(services, "refresh_network_snapshot", _fail)

    with (
        caplog.at_level(logging.INFO, logger="apps.network"),
        pytest.raises(NetworkSnapshotFailed) as caught,
    ):
        _run(is_eager=False)

    error = caught.value
    assert str(error) == "Network snapshot refresh failed (MadeUpError)."
    assert error.__suppress_context__ is True
    assert error.__cause__ is None
    [line] = caplog.records
    assert line.getMessage() == "Network snapshot task failed (MadeUpError)."
    assert line.exc_info is None


def test_an_eager_failure_raises_the_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(services, "refresh_network_snapshot", _fail)

    with pytest.raises(MadeUpError):
        _run(is_eager=True)
