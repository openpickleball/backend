"""The daily review task opens app reviews too (#560).

``review_organizer_verifications`` runs the app review count as its third
step. One step's failure never skips another, and the soft time limit
stops the task at once. Made-up data only.
"""

from collections.abc import Callable
from typing import NoReturn

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from apps.clubs import tasks
from apps.clubs.rereviews import RereviewOpenFailed
from apps.matches.models import FlagReason, FlagRule, MatchFlag
from apps.matches.tests.factories import MatchFactory, direct_application
from apps.partners.models import ApplicationReview
from apps.partners.reviews import ReviewOpenFailed

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _flagged_application() -> None:
    application = direct_application()
    for _ in range(3):
        MatchFlag.objects.create(
            match=MatchFactory.create(
                direct=True, submitted_by_application=application
            ),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.DAILY_VOLUME,
        )


def test_the_task_opens_app_reviews_and_counts_them() -> None:
    assert tasks.review_organizer_verifications() == 1
    assert tasks.review_organizer_verifications() == 0

    assert ApplicationReview.objects.count() == 1


@pytest.mark.parametrize("step", ["close_stale_requests", "open_flag_rereviews"])
def test_an_earlier_steps_failure_never_skips_it(
    monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    def broken() -> NoReturn:
        raise RereviewOpenFailed(1)

    monkeypatch.setattr(tasks, step, broken)

    with pytest.raises(RereviewOpenFailed):
        tasks.review_organizer_verifications()

    assert ApplicationReview.objects.count() == 1


def test_its_own_failure_is_raised_after_the_others_ran(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []

    def broken() -> NoReturn:
        raise ReviewOpenFailed(2)

    def recorded(step: str) -> Callable[[], int]:
        def run() -> int:
            ran.append(step)
            return 0

        return run

    for step in ("close_stale_requests", "open_flag_rereviews"):
        monkeypatch.setattr(tasks, step, recorded(step))
    monkeypatch.setattr(tasks, "open_flag_reviews", broken)

    with pytest.raises(ReviewOpenFailed):
        tasks.review_organizer_verifications()

    assert ran == ["close_stale_requests", "open_flag_rereviews"]


def test_the_soft_time_limit_stops_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def out_of_time() -> NoReturn:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(tasks, "open_flag_rereviews", out_of_time)

    with pytest.raises(SoftTimeLimitExceeded):
        tasks.review_organizer_verifications()

    assert not ApplicationReview.objects.exists()
