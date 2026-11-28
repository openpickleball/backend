"""A request whose ``event_links`` is not a list is still checked
(#373 review).

The run reads such a value as no links, so it must compare the locked
row the same way, or it never stores the domain check. Made-up data
only.
"""

import pytest

from apps.clubs.models import CheckState
from apps.clubs.tasks import run_verification_checks
from apps.clubs.tests.factories import verification_request
from apps.clubs.tests.network import FakeNetwork

pytestmark = pytest.mark.django_db

TOKEN = "made-up-token"


@pytest.mark.parametrize("links", ["https://example.com/events", {"x": 1}, 3])
def test_a_non_list_value_is_read_as_no_links_and_stored(
    verification_network: FakeNetwork, links: object
) -> None:
    request = verification_request(
        website="https://example.com/made-up", event_links=links, domain_token=TOKEN
    )
    verification_network.records["_open-verification.example.com"] = [
        f"open-verification={TOKEN}"
    ]

    assert run_verification_checks(request.pk) is True

    request.refresh_from_db()
    assert request.domain_check == CheckState.PASSED
    assert request.listing_check == CheckState.NOT_RUN
    assert verification_network.fetched == []
