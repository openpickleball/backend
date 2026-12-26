"""The weekly and monthly community release tasks and their beat entries (#722,
#733, #735, ADR 0153).

A task returns nothing, so no count reaches the worker log. In a worker
an error is logged by class once and replaced by a fixed-text
``CommunityReleaseFailed``; in eager mode the original error propagates.
Made-up data only.
"""

import logging
from datetime import UTC, date, datetime
from typing import Any

import pytest
from celery.schedules import crontab
from django.conf import settings

from apps.insights import community, tasks
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tasks import CommunityReleaseFailed
from apps.insights.tests.community_data import stored
from config.celery import app as celery_app

TASKS = ["release_weekly_charts", "release_monthly_charts"]
SECRET = "made-up secret detail"


class MadeUpError(Exception):
    pass


def _fail() -> None:
    raise MadeUpError(SECRET)


def _run(name: str, *, is_eager: bool) -> Any:
    task = getattr(tasks, name)
    task.push_request(is_eager=is_eager)
    try:
        return task.run()
    finally:
        task.pop_request()


@pytest.mark.parametrize("name", TASKS)
def test_the_task_has_its_name_queue_and_limits(name: str) -> None:
    task = getattr(tasks, name)
    assert task.name == f"apps.insights.tasks.{name}"
    assert celery_app.amqp.router.route({}, task.name)["queue"].name == "ratings"
    assert (task.soft_time_limit, task.time_limit) == (240, 300)


@pytest.mark.parametrize(
    ("entry_name", "task", "minute"),
    [
        ("release-community-charts", "release_weekly_charts", 5),
        ("release-monthly-community-charts", "release_monthly_charts", 20),
    ],
)
def test_cs21_the_beat_entry_runs_daily_so_a_failed_run_is_repeated(
    entry_name: str, task: str, minute: int
) -> None:
    entry = settings.CELERY_BEAT_SCHEDULE[entry_name]
    assert entry["task"] == f"apps.insights.tasks.{task}"
    assert entry["schedule"] == crontab(hour=5, minute=minute)
    assert entry["options"] == {"expire_seconds": 3600}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "cadences"),
    [
        (
            "release_weekly_charts",
            {ReleaseCadence.WEEKLY, ReleaseCadence.PREDICTIONS},
        ),
        ("release_monthly_charts", {ReleaseCadence.MONTHLY}),
    ],
)
def test_cs22_the_task_releases_once_and_returns_nothing(
    monkeypatch: pytest.MonkeyPatch, name: str, cadences: set[ReleaseCadence]
) -> None:
    for day in (29, 30):
        now = datetime(2026, 6, day, 5, 5, tzinfo=UTC)
        monkeypatch.setattr("apps.insights.community.timezone.now", lambda now=now: now)
        assert getattr(tasks, name).delay().get() is None

    released = CommunityRelease.objects.values_list("cadence", "released_on__day")
    assert set(released) == {(cadence, 29) for cadence in cadences}


@pytest.mark.django_db
def test_the_weekly_charts_move_on_while_the_prediction_charts_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for day in (6, 13):
        now = datetime(2026, 7, day, 5, 5, tzinfo=UTC)
        monkeypatch.setattr("apps.insights.community.timezone.now", lambda now=now: now)
        tasks.release_weekly_charts.delay()

    assert stored(ReleaseCadence.WEEKLY).released_on.day == 13
    assert stored(ReleaseCadence.PREDICTIONS).released_on.day == 6


@pytest.mark.django_db
def test_an_error_in_the_prediction_charts_leaves_the_weekly_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The task fails, and the next daily run tries the prediction charts
    again."""

    def fail(today: date) -> None:
        raise MadeUpError(SECRET)

    with monkeypatch.context() as broken:
        broken.setattr(community, "prediction_charts", fail)
        with pytest.raises(CommunityReleaseFailed):
            _run("release_weekly_charts", is_eager=False)

    assert [release.cadence for release in CommunityRelease.objects.all()] == ["weekly"]

    _run("release_weekly_charts", is_eager=False)
    assert stored(ReleaseCadence.PREDICTIONS).charts


@pytest.mark.parametrize("name", TASKS)
def test_cs22_a_worker_failure_raises_fixed_text_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    monkeypatch.setattr(community, "release_prediction_charts", lambda: None)
    monkeypatch.setattr(community, name, _fail)

    with (
        caplog.at_level(logging.INFO, logger="apps.insights"),
        pytest.raises(CommunityReleaseFailed) as caught,
    ):
        _run(name, is_eager=False)

    error = caught.value
    assert str(error) == "Community release failed (MadeUpError)."
    assert error.__suppress_context__ is True
    assert error.__cause__ is None
    [line] = caplog.records
    assert line.getMessage() == "Community release task failed (MadeUpError)."
    assert line.exc_info is None


@pytest.mark.parametrize("name", TASKS)
def test_an_eager_failure_raises_the_original_error(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(community, name, _fail)

    with pytest.raises(MadeUpError):
        _run(name, is_eager=True)
