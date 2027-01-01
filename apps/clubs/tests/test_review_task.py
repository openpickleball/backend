"""The daily verification review task and the 15 minute flag check (#394,
#977). Made-up data only.

``review_organizer_verifications`` closes stale verification requests.
``open_unusual_reviews`` opens re-reviews on unusual flags, then opens app
reviews (#560, tested in ``apps/partners/tests/test_app_review_task.py``).
Each returns its count. One step's failure never skips another; the task raises after all
ran. Safe to run twice.
"""

from datetime import timedelta

import pytest
from celery.schedules import crontab
from django.conf import settings
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs import tasks, verification_questions
from apps.clubs.models import OrganizerRereview, OrganizerVerificationQuestion
from apps.clubs.tests.factories import verification_request, verified_organizer
from apps.clubs.verification_questions import ask_question
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, FlagRule, MatchFlag
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.tests.factories import MatchFactory
from config.celery import app as celery_app

pytestmark = pytest.mark.django_db


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _stale_request() -> None:
    request = verification_request()
    question = ask_question(request, actor=_moderator(), note="Made-up question.")
    OrganizerVerificationQuestion.objects.filter(pk=question.pk).update(
        asked_at=timezone.now() - timedelta(days=30)
    )


def _flagged_organizer() -> None:
    event = EventFactory.create(organizer=verified_organizer())
    for _ in range(3):
        MatchFlag.objects.create(
            match=MatchFactory.create(event=event),
            reason=FlagReason.UNUSUAL_SUBMISSION,
            rule=FlagRule.LARGE_BATCH,
        )


def test_the_task_and_its_beat_entry() -> None:
    task = tasks.review_organizer_verifications
    assert task.name == "apps.clubs.tasks.review_organizer_verifications"
    assert celery_app.amqp.router.route({}, task.name)["queue"].name == "default"
    entry = settings.CELERY_BEAT_SCHEDULE["review-organizer-verifications"]
    assert entry["task"] == task.name
    assert entry["options"] == {"expire_seconds": 3600}
    assert entry["schedule"] == crontab(hour=4, minute=25)


def test_both_tasks_run_and_a_second_run_does_nothing() -> None:
    _stale_request()
    _flagged_organizer()

    assert tasks.review_organizer_verifications() == 1
    assert tasks.open_unusual_reviews() == 1
    assert tasks.review_organizer_verifications() == 0
    assert tasks.open_unusual_reviews() == 0

    assert OrganizerRereview.objects.count() == 1


def test_a_failed_step_never_skips_the_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flagged_organizer()

    def broken(now: object = None) -> int:
        raise verification_questions.StaleCloseFailed(1)

    monkeypatch.setattr(tasks, "open_flag_reviews", broken)

    with pytest.raises(verification_questions.StaleCloseFailed):
        tasks.open_unusual_reviews()

    assert OrganizerRereview.objects.count() == 1
