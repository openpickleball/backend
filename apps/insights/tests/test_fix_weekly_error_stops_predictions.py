"""An error in the weekly charts stopped the prediction charts too (#735, ADR
0164): the task never tried them, so one broken weekly chart kept them old.
Both are tried, and the task fails when either does. Made-up data only."""

import logging
import traceback
from typing import Any

import pytest

from apps.insights import community, tasks
from apps.insights.models import CommunityRelease
from apps.insights.tasks import CommunityReleaseFailed

SECRET = "made-up secret detail"


class WeeklyError(Exception):
    pass


class PredictionError(Exception):
    pass


def _break(patch: pytest.MonkeyPatch, name: str, error: type[Exception]) -> None:
    def fail(*args: Any) -> None:
        raise error(SECRET)

    patch.setattr(community, name, fail)


def _run(*, is_eager: bool) -> None:
    task = tasks.release_weekly_charts
    task.push_request(is_eager=is_eager)
    try:
        task.run()
    finally:
        task.pop_request()


def _released() -> list[str]:
    return list(CommunityRelease.objects.values_list("cadence", flat=True))


@pytest.mark.django_db
def test_the_prediction_charts_are_made_when_the_weekly_ones_fail(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _break(monkeypatch, "weekly_charts", WeeklyError)

    with pytest.raises(CommunityReleaseFailed) as caught:
        _run(is_eager=False)

    assert _released() == ["predictions"]
    assert str(caught.value) == "Community release failed (WeeklyError)."
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    assert SECRET not in caplog.text


@pytest.mark.django_db
def test_two_errors_are_both_logged_and_neither_text_leaks(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _break(monkeypatch, "weekly_charts", WeeklyError)
    _break(monkeypatch, "prediction_charts", PredictionError)

    with (
        caplog.at_level(logging.INFO, logger="apps.insights"),
        pytest.raises(CommunityReleaseFailed) as caught,
    ):
        _run(is_eager=False)

    assert _released() == []
    assert [record.getMessage() for record in caplog.records] == [
        "Community release task failed (WeeklyError).",
        "Community release task failed (PredictionError).",
    ]
    assert all(record.exc_info is None for record in caplog.records)
    assert SECRET not in "".join(traceback.format_exception(caught.value))


@pytest.mark.django_db
def test_an_eager_run_makes_them_too_and_raises_the_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _break(monkeypatch, "weekly_charts", WeeklyError)

    with pytest.raises(WeeklyError):
        _run(is_eager=True)

    assert _released() == ["predictions"]
