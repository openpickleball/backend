"""The checklist of a closed request shows its question as unanswered
(#394).

A question still unanswered when its request closed is not open: the
checklist shows "Unanswered question asked" with its time, no answer-by
date, and its note as escaped text. Made-up data only.
"""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import OrganizerVerificationQuestion
from apps.clubs.tests.factories import verification_request
from apps.clubs.verification_questions import ask_question, close_stale_requests
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db


def test_a_closed_requests_question_is_unanswered_not_open() -> None:
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    request = verification_request()
    question = ask_question(request, actor=moderator, note="Made-up <i>question</i>")
    OrganizerVerificationQuestion.objects.filter(pk=question.pk).update(
        asked_at=timezone.now() - timedelta(days=20)
    )
    assert close_stale_requests() == 1
    client = Client()
    client.force_login(moderator)

    page = client.get(
        reverse("admin:clubs_organizerverificationrequest_change", args=[request.pk])
    ).content.decode()

    assert "Unanswered question asked" in page
    assert "Made-up &lt;i&gt;question&lt;/i&gt;" in page
    assert "Open question" not in page
    assert "Answer by" not in page
    assert "No open question" not in page
    assert "Questions answered: 0" in page
