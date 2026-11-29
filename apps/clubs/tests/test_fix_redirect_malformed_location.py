"""A malformed redirect Location never breaks the check run (#373 review).

``urljoin`` and ``urlsplit`` raise ``ValueError`` on some Location
values. The link's result stays ``redirect`` with no host, and the run
still stores every result. Made-up data only.
"""

import pytest

from apps.clubs.models import CheckState
from apps.clubs.tasks import run_verification_checks
from apps.clubs.tests.factories import verification_request
from apps.clubs.tests.network import FakeNetwork, page

pytestmark = pytest.mark.django_db

LINK = "https://example.com/made-up-ladder/events"


@pytest.mark.parametrize("location", ["https://[", "//[::1", "https://a]b/"])
def test_a_malformed_location_is_a_redirect_with_no_host(
    verification_network: FakeNetwork, location: str
) -> None:
    request = verification_request(website="", event_links=[LINK])
    verification_network.pages[LINK] = page(status=302, headers={"Location": location})

    assert run_verification_checks(request.pk) is True

    request.refresh_from_db()
    assert request.listing_check == CheckState.FAILED
    [result] = request.listing_results
    assert result["reason"] == "redirect"
    assert result["status"] == 302
    assert result["redirect_host"] is None
