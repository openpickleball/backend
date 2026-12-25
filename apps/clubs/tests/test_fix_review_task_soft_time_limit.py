"""The verification review task stops at its soft time limit (#394).

One step's failure must not skip the other, but Celery's soft time limit
means the task is out of time: it stops at once, and the second step
does not start. The notice email path does not swallow it either.
Made-up data only.
"""

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone

from apps.clubs import tasks, verification_questions
from apps.clubs.emails import NOTICE_QUESTION
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerMemberFactory, verification_request

pytestmark = pytest.mark.django_db


def test_a_soft_time_limit_in_step_one_skips_step_two(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def out_of_time(now: object = None) -> int:
        raise SoftTimeLimitExceeded

    def second(now: object = None) -> int:
        calls.append("second")
        return 0

    monkeypatch.setattr(tasks, "close_stale_requests", out_of_time)
    monkeypatch.setattr(tasks, "open_flag_rereviews", second)

    with pytest.raises(SoftTimeLimitExceeded):
        tasks.review_organizer_verifications()

    assert calls == []


def test_the_notice_path_does_not_swallow_a_soft_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = verification_request()

    def out_of_time(*args: object, **kwargs: object) -> None:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(verification_questions, "queue_email", out_of_time)

    OrganizerMemberFactory.create(organizer=request.organizer, role=MemberRole.ADMIN)

    with pytest.raises(SoftTimeLimitExceeded):
        verification_questions.send_notices(
            organizer_id=request.organizer_id,
            organizer_code=request.organizer.public_code,
            kind=NOTICE_QUESTION,
            answer_by=timezone.now(),
        )
