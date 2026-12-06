"""Keeping removed Clubs' codes never stores more than CLUBS_MAX (#470).

The form's codes always win. A removed Club's code keeps its stored
place only while the total stays within ``CLUBS_MAX``; the extra removed
codes are dropped from the end of the stored order. Made-up data only.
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
from apps.clubs.verification_requests import CLUBS_MAX
from apps.matches.permissions import MODERATOR_GROUP
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _setup(
    deleted: int,
) -> tuple[OrganizerVerificationRequest, Client, str, list[str]]:
    clubs = ClubFactory.create_batch(CLUBS_MAX)
    request = verification_request(clubs=clubs)
    stored = list(request.club_codes)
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
    # Delete Clubs from the middle of the stored order.
    Club.objects.filter(pk__in=[club.pk for club in clubs[3 : 3 + deleted]]).delete()
    client = Client()
    client.force_login(admin)
    path = (
        f"/api/v1/organizer/organizers/{request.organizer.public_code}"
        "/verification-request"
    )
    return request, client, path, stored


def _patch(client: Client, path: str, body: dict[str, object]) -> int:
    with mock.patch.object(tasks.run_verification_checks, "delay"):
        response = client.patch(
            path, data=json.dumps(body), content_type="application/json"
        )
    return response.status_code


def test_a_full_form_wins_over_a_removed_clubs_code() -> None:
    request, client, path, stored = _setup(deleted=1)
    form = client.get(path).json()["form"]
    added = ClubFactory.create().public_code
    codes = [*form["clubs"], added]

    status = _patch(client, path, {**form, "clubs": codes})

    assert status == 200
    request.refresh_from_db()
    assert len(request.club_codes) == CLUBS_MAX
    assert set(codes) <= set(request.club_codes)
    assert stored[3] not in request.club_codes


def test_the_unchanged_form_keeps_every_removed_code_within_the_cap() -> None:
    request, client, path, stored = _setup(deleted=2)
    form = client.get(path).json()["form"]

    status = _patch(client, path, form)

    assert status == 200
    assert len(form["clubs"]) == CLUBS_MAX - 2
    request.refresh_from_db()
    assert request.club_codes == stored
    event = AuditEvent.objects.get(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHANGE
    )
    assert isinstance(event.after, dict)
    assert "club_codes" not in event.after["fields"]
