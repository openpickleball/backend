"""A one-pass ``update_fields`` reaches Django whole from the saves that
also read it (#889): a Partner Application's and a Club Organizer Grant's.
Made-up data only.
"""

import pytest

from apps.clubs.models import ClubOrganizerGrant
from apps.clubs.tests.factories import ClubOrganizerGrantFactory, OrganizerFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db


def test_an_application_saves_the_fields_a_generator_names() -> None:
    application = PartnerApplicationFactory.create(purpose="Made-up old purpose.")
    application.name = "Made-up New Name"
    application.purpose = "Made-up new purpose."

    application.save(update_fields=(name for name in ["name"]))

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.name == "Made-up New Name"
    assert stored.purpose == "Made-up old purpose."


def test_a_club_grant_saves_the_fields_a_generator_names() -> None:
    grant = ClubOrganizerGrantFactory.create()
    old_club = grant.club_id
    new = OrganizerFactory.create()
    grant.organizer = new
    grant.club = ClubOrganizerGrantFactory.create().club

    grant.save(update_fields=(name for name in ["organizer"]))

    stored = ClubOrganizerGrant.objects.get(pk=grant.pk)
    assert stored.organizer_id == new.pk
    assert stored.club_id == old_club
