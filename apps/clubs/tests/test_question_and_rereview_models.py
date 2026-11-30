"""The Moderator Question and Re-review models (#394). Made-up data only."""

import pytest
from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.clubs.models import (
    OrganizerRereview,
    OrganizerVerificationQuestion,
    RereviewTrigger,
)
from apps.clubs.tests.factories import OrganizerFactory, verification_request
from apps.matches.permissions import MODERATOR_GROUP, MODERATOR_PERMISSIONS

pytestmark = pytest.mark.django_db

NOTE = "Made-up question for the organizer."


def test_two_open_questions_on_one_request_are_refused_by_the_database() -> None:
    request = verification_request()
    OrganizerVerificationQuestion.objects.create(request=request, note=NOTE)

    with pytest.raises(IntegrityError), transaction.atomic():
        OrganizerVerificationQuestion.objects.create(request=request, note=NOTE)


def test_an_answered_question_allows_a_new_open_one() -> None:
    request = verification_request()
    OrganizerVerificationQuestion.objects.create(
        request=request, note=NOTE, answered_at=timezone.now()
    )

    OrganizerVerificationQuestion.objects.create(request=request, note=NOTE)

    assert request.questions.count() == 2


def test_two_open_rereviews_on_one_organizer_are_refused_by_the_database() -> None:
    organizer = OrganizerFactory.create()
    OrganizerRereview.objects.create(
        organizer=organizer, trigger=RereviewTrigger.ADMIN_ADDED
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        OrganizerRereview.objects.create(
            organizer=organizer, trigger=RereviewTrigger.UNUSUAL_FLAGS, flag_count=3
        )


def test_a_closed_rereview_allows_a_new_open_one() -> None:
    organizer = OrganizerFactory.create()
    OrganizerRereview.objects.create(
        organizer=organizer,
        trigger=RereviewTrigger.ADMIN_ADDED,
        closed_at=timezone.now(),
        close_rule="moderator",
    )

    OrganizerRereview.objects.create(
        organizer=organizer, trigger=RereviewTrigger.ADMIN_ADDED
    )

    assert organizer.rereviews.count() == 2


def test_an_unknown_trigger_is_refused_by_the_database() -> None:
    organizer = OrganizerFactory.create()

    with pytest.raises(IntegrityError), transaction.atomic():
        OrganizerRereview.objects.create(organizer=organizer, trigger="made_up")


def test_an_organizer_with_a_rereview_cannot_be_deleted() -> None:
    organizer = OrganizerFactory.create()
    OrganizerRereview.objects.create(
        organizer=organizer, trigger=RereviewTrigger.ADMIN_ADDED
    )

    with pytest.raises(ProtectedError):
        organizer.delete()


def test_str_names_the_row_only() -> None:
    organizer = OrganizerFactory.create(name="Made-up Person Name")
    request = verification_request(organizer)
    question = OrganizerVerificationQuestion.objects.create(request=request, note=NOTE)
    rereview = OrganizerRereview.objects.create(
        organizer=organizer, trigger=RereviewTrigger.ADMIN_ADDED
    )

    assert str(question) == f"Moderator question {question.pk}"
    assert str(rereview) == f"Organizer re-review {rereview.pk}"


def test_the_moderator_group_may_view_questions_and_rereviews() -> None:
    group = Group.objects.get(name=MODERATOR_GROUP)
    codes = {
        f"{p.content_type.app_label}.{p.codename}" for p in group.permissions.all()
    }

    for code in (
        "clubs.view_organizerverificationquestion",
        "clubs.view_organizerrereview",
    ):
        assert code in codes
        assert code in MODERATOR_PERMISSIONS
