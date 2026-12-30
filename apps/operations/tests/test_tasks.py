"""The operations tasks and their beat entries (#804, ADR 0165: OD13, OD15).

Neither task returns a value. In a worker an error is logged by class
once and replaced by a fixed-text ``OperationsTaskFailed``; in eager mode
the original error propagates. Made-up data only.
"""

import logging
from datetime import timedelta
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from celery.schedules import crontab
from django.conf import settings as django_settings
from django.utils import timezone

from apps.operations import releases, services, tasks
from apps.operations.models import DailySample, ReleaseMarker, Sample
from apps.operations.registry import floor
from apps.operations.tasks import OperationsTaskFailed
from apps.operations.tests.registering import make_metric, register
from config.celery import app as celery_app

TAKE = "apps.operations.tasks.take_samples"
ROLL_UP = "apps.operations.tasks.roll_up_samples"
SECRET = "made-up secret detail"


class MadeUpError(Exception):
    pass


def _run(task: Any, *, is_eager: bool) -> Any:
    task.push_request(is_eager=is_eager)
    try:
        return task.run()
    finally:
        task.pop_request()


CASES = [
    pytest.param(tasks.take_samples, "take_samples", id="take"),
    pytest.param(tasks.roll_up_samples, "roll_up", id="roll_up"),
]


def test_the_sampling_task_has_its_name_queue_and_limits() -> None:
    task = tasks.take_samples
    assert task.name == TAKE
    assert celery_app.amqp.router.route({}, TAKE)["queue"].name == "default"
    # OD15: the whole run has 90 seconds, since everything else waits.
    assert (task.soft_time_limit, task.time_limit) == (80, 90)


def test_od15_the_sampling_entry_expires_before_the_next_is_sent() -> None:
    entry = django_settings.CELERY_BEAT_SCHEDULE["take-operations-samples"]
    assert entry["task"] == TAKE
    assert entry["schedule"] == crontab(minute="3-59/5")
    assert entry["options"] == {"expire_seconds": 120}


def test_the_daily_task_has_its_name_queue_and_limits() -> None:
    task = tasks.roll_up_samples
    assert task.name == ROLL_UP
    assert celery_app.amqp.router.route({}, ROLL_UP)["queue"].name == "default"
    assert (task.soft_time_limit, task.time_limit) == (120, 150)


def test_od13_the_daily_entry_runs_soon_after_midnight_utc() -> None:
    entry = django_settings.CELERY_BEAT_SCHEDULE["roll-up-operations-samples"]
    assert entry["task"] == ROLL_UP
    assert entry["schedule"] == crontab(hour=0, minute=27)
    assert entry["options"] == {"expire_seconds": 3600}


@pytest.mark.django_db
@pytest.mark.usefixtures("empty_registry")
def test_the_daily_task_rolls_up_and_returns_nothing() -> None:
    register(make_metric())
    at = floor(timezone.now(), timedelta(days=1)) - timedelta(hours=3)
    Sample.objects.create(metric="made_up", at=at, value=1)
    assert tasks.roll_up_samples.delay().get() is None
    assert DailySample.objects.get().day == at.date()


@pytest.mark.django_db
@pytest.mark.usefixtures("empty_registry")
def test_the_sampling_task_stores_samples_and_returns_nothing() -> None:
    register(make_metric())
    assert tasks.take_samples.delay().get() is None
    assert Sample.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.usefixtures("empty_registry")
def test_the_sampling_task_first_reports_the_release_of_the_worker(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the samples then fail."""
    settings.SENTRY_RELEASE = "1.2.3"
    monkeypatch.setattr(releases, "_reported", set())

    def fail() -> None:
        raise MadeUpError(SECRET)

    monkeypatch.setattr(services, "take_samples", fail)
    with pytest.raises(MadeUpError):
        _run(tasks.take_samples, is_eager=True)

    row = ReleaseMarker.objects.get()
    assert (row.kind, row.value) == ("worker", "1.2.3")


@pytest.mark.parametrize(("task", "service"), CASES)
@pytest.mark.parametrize("error", [MadeUpError(SECRET), SoftTimeLimitExceeded()])
def test_a_worker_failure_raises_fixed_text_only(
    task: Any,
    service: str,
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail() -> None:
        raise error

    monkeypatch.setattr(services, service, fail)
    name = type(error).__name__

    with (
        caplog.at_level(logging.INFO, logger="apps.operations"),
        pytest.raises(OperationsTaskFailed) as caught,
    ):
        _run(task, is_eager=False)

    assert str(caught.value) == f"Operations samples task failed ({name})."
    assert caught.value.__suppress_context__ is True
    assert caught.value.__cause__ is None
    [line] = caplog.records
    assert line.levelname == "ERROR"
    assert line.getMessage() == f"Operations task {service} failed ({name})."
    assert line.exc_info is None


@pytest.mark.parametrize(("task", "service"), CASES)
def test_an_eager_failure_raises_the_original_error(
    task: Any, service: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise MadeUpError(SECRET)

    monkeypatch.setattr(services, service, fail)

    with pytest.raises(MadeUpError):
        _run(task, is_eager=True)
