"""Account deletion also clears the listing check results, which may hold
links once #373 fills them (#372 review). Made-up data only."""

import pytest

from apps.clubs.models import OrganizerVerificationRequest
from apps.clubs.tests.factories import OrganizerFactory
from apps.clubs.verification_requests import blank_free_text

pytestmark = pytest.mark.django_db


def test_blank_free_text_clears_listing_results() -> None:
    request = OrganizerVerificationRequest.objects.create(
        organizer=OrganizerFactory.create(),
        listing_results=[{"link": "https://example.com/made-up", "answers": True}],
    )

    blank_free_text(request.organizer_id)

    request.refresh_from_db()
    assert request.listing_results == []
