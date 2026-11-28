"""Repeat applicants leave out the viewer's own Organizers (#373 review).

A moderator never sees reports on, or reviews of, an Organizer they are
a member of (Clubs and organizers). The repeat applicant list names
Organizers as reported, refused, or unverified, so it leaves out every
Organizer the viewing Account is a current member of. Made-up data only.
"""

import pytest
from django.contrib.auth.models import Group, Permission
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import OrganizerReport, OrganizerReportReason
from apps.clubs.tests.factories import OrganizerMemberFactory, verification_request
from apps.clubs.verification_checks import repeat_applicants
from apps.clubs.verification_requests import close_verification_request
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db

WEBSITE = "https://example.com/made-up-ladder"


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


def _verifier() -> User:
    account: User = UserFactory.create()
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return account


def test_an_organizer_the_viewer_belongs_to_is_left_out() -> None:
    request = verification_request(website=WEBSITE)
    mine = verification_request(website="https://example.com/mine")
    close_verification_request(mine, actor=_verifier(), reason="Made-up reason.")
    OrganizerReport.objects.create(
        organizer=mine.organizer,
        reporter=UserFactory.create(),
        reason=OrganizerReportReason.values[0],
    )
    other = verification_request(website="https://example.com/other")
    close_verification_request(other, actor=_verifier(), reason="Made-up reason.")
    moderator = _moderator()
    OrganizerMemberFactory.create(organizer=mine.organizer, account=moderator)

    seen = [a.organizer for a in repeat_applicants(request, viewer=moderator)]
    all_seen = [a.organizer for a in repeat_applicants(request, viewer=_moderator())]

    assert seen == [other.organizer.public_code]
    assert sorted(all_seen) == sorted(
        [mine.organizer.public_code, other.organizer.public_code]
    )


def test_the_checklist_hides_it_from_that_moderator() -> None:
    request = verification_request(website=WEBSITE)
    mine = verification_request(website="https://example.com/mine")
    close_verification_request(mine, actor=_verifier(), reason="Made-up reason.")
    moderator = _moderator()
    OrganizerMemberFactory.create(organizer=mine.organizer, account=moderator)
    client = Client()
    client.force_login(moderator)

    response = client.get(
        reverse("admin:clubs_organizerverificationrequest_change", args=[request.pk])
    )

    assert response.status_code == 200
    page = response.content.decode()
    assert mine.organizer.public_code not in page
    assert "Repeat applicants: none found" in page
