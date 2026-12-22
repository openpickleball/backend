"""The percentile refresh task and its beat entry (issue #57, ADR 0109).

``apps.ratings.tasks.refresh_percentiles`` runs the refresh and returns
counts only. In a worker an error is logged by class once and replaced by
a fixed-text ``PercentileRefreshFailed``; in eager mode the original
error propagates. A beat entry runs it every 15 minutes, offset from the
replay. Made-up data only.
"""

import logging
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from celery.schedules import crontab
from django.conf import settings

from apps.players.tests.factories import PlayerFactory
from apps.ratings import percentiles, tasks
from apps.ratings.models import RatingPercentile
from apps.ratings.tasks import PercentileRefreshFailed
from apps.ratings.tests.factories import make_state
from config.celery import app as celery_app

TASK_NAME = "apps.ratings.tasks.refresh_percentiles"
SECRET = "made-up secret detail"


class MadeUpError(Exception):
    pass


def _fail(*args: Any, **kwargs: Any) -> Any:
    raise MadeUpError(SECRET)


def _run(*, is_eager: bool) -> Any:
    task = tasks.refresh_percentiles
    task.push_request(is_eager=is_eager)
    try:
        return task.run()
    finally:
        task.pop_request()


@pytest.fixture
def ratings_logs(
    caplog: pytest.LogCaptureFixture,
) -> Iterator[pytest.LogCaptureFixture]:
    with caplog.at_level(logging.INFO, logger="apps.ratings"):
        yield caplog


def test_the_task_has_its_explicit_name() -> None:
    assert tasks.refresh_percentiles.name == TASK_NAME


def test_the_task_routes_to_the_ratings_queue() -> None:
    route = celery_app.amqp.router.route({}, TASK_NAME)
    assert route["queue"].name == "ratings"


def test_the_task_limits_stay_under_the_visibility_timeout() -> None:
    assert tasks.refresh_percentiles.soft_time_limit == 240
    assert tasks.refresh_percentiles.time_limit == 300


def test_the_beat_entry_runs_every_15_minutes_after_the_replay() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["refresh-rating-percentiles"]
    assert entry["task"] == TASK_NAME
    assert entry["schedule"] == crontab(minute="5-59/15")
    assert entry["options"] == {"expire_seconds": 900}


@pytest.mark.django_db
def test_the_task_stores_percentiles_and_returns_counts_only(
    ratings_logs: pytest.LogCaptureFixture,
) -> None:
    players = [PlayerFactory.create() for _ in range(20)]
    for value, player in enumerate(players):
        make_state(
            player,
            rating_format="singles",
            rating=float(value),
            established=True,
            calculated_as_of=date(2026, 3, 31),
        )

    result = tasks.refresh_percentiles.delay().get()

    assert result == {"stored": 20, "changed": 20, "removed": 0}
    assert RatingPercentile.objects.count() == 20
    for record in ratings_logs.records:
        for player in players:
            assert player.public_code not in record.getMessage()


@pytest.mark.django_db
def test_a_worker_failure_raises_fixed_text_only(
    monkeypatch: pytest.MonkeyPatch, ratings_logs: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(percentiles, "refresh_percentiles", _fail)

    with pytest.raises(PercentileRefreshFailed) as caught:
        _run(is_eager=False)

    error = caught.value
    assert SECRET not in str(error)
    assert "MadeUpError" in str(error)
    assert error.__suppress_context__ is True
    assert error.__cause__ is None
    for record in ratings_logs.records:
        assert SECRET not in record.getMessage()
        assert record.exc_info is None
    [line] = [r for r in ratings_logs.records if r.name == "apps.ratings.tasks"]
    assert "MadeUpError" in line.getMessage()


@pytest.mark.django_db
def test_an_eager_failure_raises_the_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(percentiles, "refresh_percentiles", _fail)

    with pytest.raises(MadeUpError):
        _run(is_eager=True)
