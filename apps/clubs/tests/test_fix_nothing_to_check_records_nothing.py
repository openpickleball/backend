"""A run with nothing to check writes nothing (#373 review).

With no website and no event links (Account deletion's blanking, for
example), neither check runs, so no field changes and no Audit Event is
recorded. Made-up data only.
"""

import pytest

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import CheckState
from apps.clubs.tasks import run_verification_checks
from apps.clubs.tests.factories import verification_request
from apps.clubs.tests.network import FakeNetwork

pytestmark = pytest.mark.django_db


def test_no_website_and_no_links_records_no_event(
    verification_network: FakeNetwork,
) -> None:
    request = verification_request(website="", event_links=[])

    assert run_verification_checks(request.pk) is False

    request.refresh_from_db()
    assert request.domain_check == CheckState.NOT_RUN
    assert request.listing_check == CheckState.NOT_RUN
    assert request.domain_checked_at is None
    assert request.listings_checked_at is None
    assert verification_network.calls == 0
    assert not AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CHECK
    ).exists()
