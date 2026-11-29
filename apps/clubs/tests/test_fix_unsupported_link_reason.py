"""A link form the check does not support is not "address not allowed"
(#373 review).

The client refuses a link for its syntax (a non-ASCII path, a stray
``%``), a port other than 443, or a user name, before any address is
looked at. Telling the moderator the address is not allowed misleads,
so these get their own reason. A refused host or address keeps
``refused``. Made-up data only.
"""

import pytest

from apps.clubs.tests.network import FakeNetwork
from apps.clubs.verification_checks import check_listings, listing_reason_text
from apps.outbound_http.client import DestinationRefused, RefusalReason

UNSUPPORTED = "link form not supported by the check"


@pytest.mark.parametrize(
    "link",
    [
        "https://example.com/café",
        "https://example.com/100%",
        "https://example.com:8443/events",
        "https://user@example.com/events",
    ],
)
def test_an_unsupported_link_form_has_its_own_reason(
    verification_network: FakeNetwork, link: str
) -> None:
    _, [result] = check_listings([link], "example.com")

    assert result["result"] == "failed"
    assert result["reason"] == "unsupported_link"
    assert listing_reason_text(result) == UNSUPPORTED


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        (RefusalReason.SYNTAX, "unsupported_link"),
        (RefusalReason.PORT, "unsupported_link"),
        (RefusalReason.CREDENTIALS, "unsupported_link"),
        (RefusalReason.HOST, "refused"),
        (RefusalReason.IP_LITERAL_FORM, "refused"),
        (RefusalReason.ADDRESS, "refused"),
    ],
)
def test_each_refusal_reason_maps_to_its_code(
    verification_network: FakeNetwork, reason: RefusalReason, code: str
) -> None:
    link = "https://example.com/events"
    verification_network.pages[link] = DestinationRefused(reason)

    _, [result] = check_listings([link], "example.com")

    assert result["reason"] == code
