"""A request stores its named Clubs as OPEN Codes, not links (#372
review): deleting a Club keeps the code on the request, the Club admin's
delete page lists no request, and the evidence reads current grants by
code. Made-up data only."""

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import (
    Club,
    ClubOrganizerGrant,
    EvidenceLevel,
    OrganizerVerificationRequest,
)
from apps.clubs.tests.factories import ClubFactory, OrganizerFactory
from apps.clubs.verification_requests import evidence_level_met

pytestmark = pytest.mark.django_db


def _request(codes: list[str]) -> OrganizerVerificationRequest:
    return OrganizerVerificationRequest.objects.create(
        organizer=OrganizerFactory.create(),
        event_links=["https://example.com/made-up-ladder/events"],
        attests_honest_results=True,
        attests_no_players_under_13=True,
        attests_void_and_unverify=True,
        club_codes=codes,
    )


def test_a_deleted_club_keeps_its_code_on_the_request() -> None:
    club = ClubFactory.create()
    request = _request([club.public_code])
    code = club.public_code

    Club.objects.filter(pk=club.pk).delete()

    request.refresh_from_db()
    assert request.club_codes == [code]


def test_the_club_delete_page_lists_no_request() -> None:
    club = ClubFactory.create()
    _request([club.public_code])
    client = Client()
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))

    page = client.get(
        reverse("admin:clubs_club_delete", args=[club.pk])
    ).content.decode()
    # The page's own content, not the admin's navigation, which links
    # every model's list. Django names cascaded link rows without a space
    # ("Organizerverificationrequest-club relationships").
    content = page.split('id="content"', 1)[1]

    assert "verificationrequest" not in content.lower().replace(" ", "")


def test_the_evidence_reads_current_grants_by_code() -> None:
    granted, unnamed = ClubFactory.create_batch(2)
    request = _request([granted.public_code])
    ClubOrganizerGrant.objects.create(club=unnamed, organizer=request.organizer)
    assert evidence_level_met(request) is None

    ClubOrganizerGrant.objects.create(club=granted, organizer=request.organizer)

    assert evidence_level_met(request) == EvidenceLevel.BASIC
