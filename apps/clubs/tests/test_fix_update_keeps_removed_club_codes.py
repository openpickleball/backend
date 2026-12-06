"""Answering a question keeps the codes of Clubs deleted since (#470).

The admins' form lists only Clubs that exist now, so the update must not
read a missing code as one the admin dropped: a Club delete keeps the
stored codes for moderators. A removed Club's code keeps its stored
place, and the form's codes fill the other places in order. Made-up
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
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import tasks
from apps.clubs.models import Club, MemberRole, OrganizerVerificationRequest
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


def _setup() -> tuple[OrganizerVerificationRequest, Client, str, str, str]:
    gone = ClubFactory.create()
    kept = ClubFactory.create()
    request = verification_request(clubs=[gone, kept])
    admin: User = UserFactory.create()
    EmailAddress.objects.create(
        user=admin, email=admin.email, verified=True, primary=True
    )
    enroll_totp(admin)
    PlayerFactory.create(account=admin)
    OrganizerMemberFactory.create(
        organizer=request.organizer, account=admin, role=MemberRole.ADMIN
    )
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    ask_question(request, actor=moderator, note="Made-up question.")
    gone_code, kept_code = gone.public_code, kept.public_code
    Club.objects.filter(pk=gone.pk).delete()
    client = Client()
    client.force_login(admin)
    path = f"{BASE}/{request.organizer.public_code}/verification-request"
    return request, client, path, gone_code, kept_code


def _patch(client: Client, path: str, body: dict[str, object]) -> int:
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        response = client.patch(
            path, data=json.dumps(body), content_type="application/json"
        )
    return response.status_code


def _changed_fields(request: OrganizerVerificationRequest) -> list[str]:
    event = AuditEvent.objects.get(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE
    )
    after = event.after
    assert isinstance(after, dict)
    fields = after["fields"]
    assert isinstance(fields, list)
    return fields


def test_the_unchanged_form_keeps_a_removed_clubs_code() -> None:
    request, client, path, gone, kept = _setup()
    form = client.get(path).json()["form"]

    status = _patch(client, path, form)

    assert status == 200
    request.refresh_from_db()
    assert request.club_codes == [gone, kept]
    assert "club_codes" not in _changed_fields(request)


def test_dropping_a_club_keeps_the_removed_code_in_its_place() -> None:
    request, client, path, gone, kept = _setup()
    other = ClubFactory.create()
    form = client.get(path).json()["form"]

    status = _patch(client, path, {**form, "clubs": [other.public_code]})

    assert status == 200
    request.refresh_from_db()
    assert request.club_codes == [gone, other.public_code]
    assert kept not in request.club_codes
    assert "club_codes" in _changed_fields(request)
