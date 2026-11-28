"""The domain is the website's host only (#373 review).

The client refuses a whole URL for reasons that are not about its host
(a trailing dot, a non-ASCII or stray ``%`` path or query, a port), so
the domain is read from the host alone and only ``https://<host>/`` is
checked. IP addresses and bad hosts still give no domain. The domain
check, ``on_domain``, the address line, and repeat applicants all read
the same host. Made-up data only.
"""

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.clubs.models import CheckState
from apps.clubs.tests.factories import verification_request, verify_login_address
from apps.clubs.tests.network import FakeNetwork, page
from apps.clubs.verification_checks import (
    address_on_website,
    check_domain,
    check_listings,
    website_domain,
)

pytestmark = pytest.mark.django_db

TOKEN = "made-up-token-0123456789abcdefghijklmnopqrstu"
WEBSITES = [
    "https://example.com./made-up",
    "https://Example.com/café",
    "https://example.com/100%",
    "https://example.com/?q=%zz",
    "https://example.com:8443/made-up",
]


@pytest.mark.parametrize("website", WEBSITES)
def test_the_domain_is_the_host_whatever_the_rest(website: str) -> None:
    assert website_domain(website) == "example.com"


@pytest.mark.parametrize(
    "website",
    [
        "https://203.0.113.5/made-up",
        "https://[2001:db8::1]/made-up",
        "https://10.0.0.1/",
        "https://exa_mple.com/",
        "https://example..com/",
        "",
    ],
)
def test_ip_addresses_and_bad_hosts_still_give_no_domain(website: str) -> None:
    assert website_domain(website) is None


@pytest.mark.parametrize("website", WEBSITES)
def test_the_record_on_the_host_passes(
    verification_network: FakeNetwork, website: str
) -> None:
    verification_network.records["_open-verification.example.com"] = [
        f"open-verification={TOKEN}"
    ]

    assert check_domain(website, TOKEN) == CheckState.PASSED


def test_the_file_is_fetched_on_the_host_at_443(
    verification_network: FakeNetwork,
) -> None:
    file = "https://example.com/.well-known/open-verification.txt"
    verification_network.pages[file] = page(body=f"open-verification={TOKEN}".encode())

    assert check_domain("https://example.com:8443/made-up", TOKEN) == CheckState.PASSED
    assert verification_network.fetched == [file]


@pytest.mark.parametrize("website", WEBSITES)
def test_on_domain_uses_the_same_host(
    verification_network: FakeNetwork, website: str
) -> None:
    link = "https://events.example.com./made-up"
    verification_network.pages[link] = page()

    _, [result] = check_listings([link], website_domain(website))

    assert result["on_domain"] is True


def test_the_address_line_reads_the_same_domain() -> None:
    request = verification_request(website="https://example.com./café")
    admin = verify_login_address(UserFactory.create(email="made.up@example.com"))
    record_event(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE,
        target=request,
        actor=admin,
        after={"organizer": request.organizer.public_code},
    )

    assert address_on_website(request) == "yes"


def test_an_ip_website_gives_no_domain_to_the_address_line() -> None:
    request = verification_request(website="https://203.0.113.5/made-up")
    admin = verify_login_address(UserFactory.create(email="made.up@example.com"))
    record_event(
        action=AuditAction.ORGANIZER_VERIFICATION_REQUEST_CREATE,
        target=request,
        actor=admin,
        after={"organizer": request.organizer.public_code},
    )

    assert address_on_website(request) == "no"
