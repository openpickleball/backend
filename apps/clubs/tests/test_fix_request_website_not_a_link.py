"""The request admin shows the website as escaped text, never a live link
(#372 review). Event links are plain text already. Made-up data only."""

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import OrganizerVerificationRequest
from apps.clubs.tests.factories import OrganizerFactory
from apps.matches.permissions import MODERATOR_GROUP

pytestmark = pytest.mark.django_db

WEBSITE = "https://example.com/made-up-site?a=1&b=2"


def test_the_website_is_shown_as_text_with_no_anchor() -> None:
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    request = OrganizerVerificationRequest.objects.create(
        organizer=OrganizerFactory.create(),
        website=WEBSITE,
        event_links=["https://example.com/made-up-ladder/events"],
    )
    client = Client()
    client.force_login(moderator)

    page = client.get(
        reverse("admin:clubs_organizerverificationrequest_change", args=[request.pk])
    ).content.decode()

    assert "https://example.com/made-up-site?a=1&amp;b=2" in page
    assert 'href="https://example.com/made-up-site' not in page
