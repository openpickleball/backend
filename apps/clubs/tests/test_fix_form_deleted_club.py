"""The form round trip survives a deleted Club (#470).

Staff may delete a Club a verification request names; the request keeps
its code for moderators. The admins' ``form.clubs`` lists only Clubs that
exist now, in the stored order, so sending the form back unchanged
answers a moderator's question instead of a 422 on ``clubs``. Made-up
data only.
"""

import json
from collections.abc import Iterator
from unittest import mock

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs import tasks
from apps.clubs.models import Club, MemberRole
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerMemberFactory,
    verification_request,
)
from apps.clubs.verification_questions import ask_question
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

BASE = "/api/v1/organizer/organizers"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _admin() -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def test_a_deleted_club_leaves_the_form_and_the_answer_still_goes_through() -> None:
    gone = ClubFactory.create()
    kept = ClubFactory.create()
    request = verification_request(clubs=[gone, kept])
    stored = list(request.club_codes)
    admin = _admin()
    OrganizerMemberFactory.create(
        organizer=request.organizer, account=admin, role=MemberRole.ADMIN
    )
    ask_question(request, actor=_moderator(), note="Made-up question.")
    Club.objects.filter(pk=gone.pk).delete()
    client = Client()
    client.force_login(admin)
    path = f"{BASE}/{request.organizer.public_code}/verification-request"

    form = client.get(path).json()["form"]
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        answered = client.patch(
            path, data=json.dumps(form), content_type="application/json"
        )

    assert form["clubs"] == [kept.public_code]
    assert answered.status_code == 200, answered.content
    assert answered.json()["question"] is None
    request.refresh_from_db()
    assert request.questions.get().answered_at is not None
    assert stored == [gone.public_code, kept.public_code]
