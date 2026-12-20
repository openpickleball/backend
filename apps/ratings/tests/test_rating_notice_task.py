"""The daily Rating Notice task and its beat entry (#58, ADR 0145).

``apps.ratings.tasks.send_rating_notices`` runs the sender on the
``email`` queue, late in the UTC day, so match notice digests take the
day's share of the email budget first. Made-up data only.
"""

import logging
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from celery.schedules import crontab
from django.conf import settings

from apps.ratings import notices, tasks
from config.celery import app as celery_app

TASK_NAME = "apps.ratings.tasks.send_rating_notices"
SECRET = "made-up secret detail"


class MadeUpError(Exception):
    pass


def _fail(*args: Any, **kwargs: Any) -> Any:
    raise MadeUpError(SECRET)


def _run(*, is_eager: bool) -> Any:
    task = tasks.send_rating_notices
    task.push_request(is_eager=is_eager)
    try:
        return task.run()
    finally:
        task.pop_request()


def test_the_task_routes_to_the_email_queue() -> None:
    assert tasks.send_rating_notices.name == TASK_NAME
    assert celery_app.amqp.router.route({}, TASK_NAME)["queue"].name == "email"


@pytest.mark.parametrize("name", ["replay_ratings", "refresh_percentiles"])
def test_the_other_rating_tasks_stay_on_the_ratings_queue(name: str) -> None:
    route = celery_app.amqp.router.route({}, f"apps.ratings.tasks.{name}")
    assert route["queue"].name == "ratings"


def test_the_task_has_limits_under_the_visibility_timeout() -> None:
    task = tasks.send_rating_notices
    visibility = settings.CELERY_BROKER_TRANSPORT_OPTIONS["visibility_timeout"]
    assert (task.soft_time_limit, task.time_limit) == (540, 600)
    assert visibility > 600


def test_beat_runs_it_once_a_day_after_the_day_s_digests() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["send-rating-notices"]
    assert entry["task"] == TASK_NAME
    assert entry["schedule"] == crontab(hour=23, minute=20)
    assert entry["options"] == {"expire_seconds": 1800}


@pytest.mark.django_db
def test_the_task_returns_counts_only() -> None:
    assert _run(is_eager=False) == {
        "sent": 0,
        "dropped": 0,
        "deferred": 0,
        "busy": 0,
        "failed": 0,
    }


@pytest.mark.parametrize("error", [MadeUpError, SoftTimeLimitExceeded])
def test_a_worker_failure_raises_fixed_text_only(
    error: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail() -> Any:
        raise error(SECRET)

    monkeypatch.setattr(notices, "send_rating_notices", fail)

    with (
        caplog.at_level(logging.INFO, logger="apps.ratings"),
        pytest.raises(tasks.RatingNoticesFailed) as caught,
    ):
        _run(is_eager=False)

    assert str(caught.value) == f"Rating notices failed ({error.__name__})."
    assert caught.value.__suppress_context__ is True
    assert caplog.messages == [f"Rating notice task failed ({error.__name__})."]


def test_an_eager_failure_raises_the_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notices, "send_rating_notices", _fail)

    with pytest.raises(MadeUpError, match=SECRET):
        _run(is_eager=True)
