"""The moderator checklist says, per named Club, whether one of its admins
is also a member of the Organizer, so a self-made Club grant shows
(#372 review). It is information only: the evidence level is the same.
A closed request shows "Closed" in place of the level met now. Made-up
data only."""

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import (
    ClubOrganizerGrant,
    ClubRole,
    ClubRoleKind,
    EvidenceLevel,
    MemberRole,
    OrganizerMember,
    OrganizerVerificationRequest,
)
from apps.clubs.tests.factories import ClubFactory, OrganizerFactory
from apps.clubs.verification_requests import evidence_level_met
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db


def _page(request: OrganizerVerificationRequest) -> str:
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client = Client()
    client.force_login(moderator)
    return client.get(
        reverse("admin:clubs_organizerverificationrequest_change", args=[request.pk])
    ).content.decode()


def _request(**fields: object) -> OrganizerVerificationRequest:
    return OrganizerVerificationRequest.objects.create(
        organizer=OrganizerFactory.create(),
        event_links=["https://example.com/made-up-ladder/events"],
        attests_honest_results=True,
        attests_no_players_under_13=True,
        attests_void_and_unverify=True,
        **fields,
    )


def test_a_club_sharing_an_admin_is_named_and_the_level_is_unchanged() -> None:
    shared, separate = ClubFactory.create_batch(2)
    request = _request(club_codes=[shared.public_code, separate.public_code])
    person = UserFactory.create()
    ClubRole.objects.create(club=shared, account=person, role=ClubRoleKind.ADMIN)
    OrganizerMember.objects.create(
        organizer=request.organizer, account=person, role=MemberRole.ADMIN
    )
    for club in (shared, separate):
        ClubOrganizerGrant.objects.create(club=club, organizer=request.organizer)

    page = _page(request)

    assert f"{shared.public_code}: shares an admin with this organizer" in page
    assert f"{separate.public_code}: shares no admin with this organizer" in page
    assert "Evidence level met now: Basic" in page
    assert evidence_level_met(request) == EvidenceLevel.BASIC


def test_a_closed_request_shows_closed() -> None:
    request = _request(closed_at=timezone.now())

    page = _page(request)

    assert "Evidence level met now" not in page
    assert "Status: Closed" in page
