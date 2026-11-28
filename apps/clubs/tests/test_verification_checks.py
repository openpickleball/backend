"""The Organizer evidence checks themselves (#373, ADR 0064).

The domain check passes when the website's host publishes the request's
token as a TXT record at ``_open-verification.<host>`` or as a line of
``/.well-known/open-verification.txt``. The listing check fetches each
event link once and stores a fixed-key result. Every HTTP request goes
through the outbound client and every lookup through the system
resolver; the root conftest's ``verification_network`` stands in for
both, so nothing here reaches a real site. Made-up hosts only.
"""

import ast
from pathlib import Path
from typing import Any

import dns.exception
import dns.resolver
import pytest
from django.test import override_settings

from apps.clubs import verification_checks
from apps.clubs.models import CheckState
from apps.clubs.tests.network import FakeNetwork, page
from apps.clubs.verification_checks import (
    ListingReason,
    check_domain,
    check_listings,
    listing_reason_text,
    website_domain,
)
from apps.outbound_http import client as outbound_client
from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    RefusalReason,
    ResponseTooLarge,
)

TOKEN = "made-up-token-0123456789abcdefghijklmnopqrstu"
VALUE = f"open-verification={TOKEN}"
WEBSITE = "https://example.com/made-up-ladder"
RECORD = "_open-verification.example.com"
FILE = "https://example.com/.well-known/open-verification.txt"
LINK = "https://example.com/made-up-ladder/events"
RESULT_KEYS = {"position", "result", "reason", "status", "on_domain", "redirect_host"}


# The domain


def test_the_domain_is_the_website_host_in_lowercase() -> None:
    assert website_domain("https://Events.Example.COM/ladder") == "events.example.com"


@pytest.mark.parametrize(
    "website",
    ["", "https://203.0.113.5/ladder", "https://10.0.0.1/", "http://example.com/"],
)
def test_no_usable_domain(website: str) -> None:
    assert website_domain(website) is None


def test_no_website_runs_no_domain_check(verification_network: FakeNetwork) -> None:
    assert check_domain("", TOKEN) is None
    assert verification_network.calls == 0


@pytest.mark.parametrize(
    "website", ["https://203.0.113.5/ladder", "https://10.0.0.1/", "http://example.com"]
)
def test_an_ip_or_refused_website_fails_without_a_request(
    verification_network: FakeNetwork, website: str
) -> None:
    assert check_domain(website, TOKEN) == CheckState.FAILED
    assert verification_network.calls == 0


def test_a_blank_token_fails_without_a_request(
    verification_network: FakeNetwork,
) -> None:
    verification_network.records[RECORD] = ["open-verification="]

    assert check_domain(WEBSITE, "") == CheckState.FAILED
    assert verification_network.calls == 0


def test_the_txt_record_passes(verification_network: FakeNetwork) -> None:
    verification_network.records[RECORD] = ["v=spf1 -all", VALUE]

    assert check_domain(WEBSITE, TOKEN) == CheckState.PASSED
    assert verification_network.looked_up == [RECORD]


@pytest.mark.parametrize(
    "strings",
    [[f"{VALUE}x"], [f" {VALUE}"], [VALUE.upper()], ["open-verification=other"], []],
)
def test_a_txt_record_must_match_exactly(
    verification_network: FakeNetwork, strings: list[str]
) -> None:
    verification_network.records[RECORD] = strings

    assert check_domain(WEBSITE, TOKEN) == CheckState.FAILED


@pytest.mark.parametrize(
    "error",
    [
        dns.resolver.NXDOMAIN(),  # type: ignore[no-untyped-call]
        dns.resolver.NoAnswer(),  # type: ignore[no-untyped-call]
        dns.resolver.NoNameservers(),  # type: ignore[no-untyped-call]
        dns.exception.Timeout(),  # type: ignore[no-untyped-call]
        dns.resolver.NoResolverConfiguration(),  # type: ignore[no-untyped-call]
    ],
)
def test_a_dns_error_fails_the_record_method(
    verification_network: FakeNetwork, error: Exception
) -> None:
    verification_network.records[RECORD] = error
    verification_network.pages[FILE] = page(body=f"{VALUE}\n".encode())

    assert check_domain(WEBSITE, TOKEN) == CheckState.PASSED


def test_the_well_known_file_passes(verification_network: FakeNetwork) -> None:
    verification_network.pages[FILE] = page(
        body=f"made-up first line\r\n   {VALUE}  \n".encode()
    )

    assert check_domain(WEBSITE, TOKEN) == CheckState.PASSED
    assert verification_network.fetched == [FILE]


@pytest.mark.parametrize(
    "answer",
    [
        page(status=301, headers={"Location": FILE}),
        page(status=404, body=VALUE.encode()),
        page(body=f"x{VALUE}".encode()),
        page(body=b"\xff\xfe" + VALUE.encode()),
        OutboundRequestFailed(FailureReason.TIMEOUT),
        ResponseTooLarge(),
        DestinationRefused(RefusalReason.ADDRESS),
    ],
)
def test_the_file_fails_without_an_exact_line_in_a_2xx(
    verification_network: FakeNetwork, answer: Any
) -> None:
    verification_network.pages[FILE] = answer

    assert check_domain(WEBSITE, TOKEN) == CheckState.FAILED


def test_both_methods_fail(verification_network: FakeNetwork) -> None:
    assert check_domain(WEBSITE, TOKEN) == CheckState.FAILED
    assert verification_network.looked_up == [RECORD]
    assert verification_network.fetched == [FILE]


# The resolver


class _Rdata:
    def __init__(self, *strings: bytes) -> None:
        self.strings = strings


class _Resolver:
    made: list["_Resolver"] = []  # noqa: RUF012

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs
        self.calls: list[tuple[Any, ...]] = []
        _Resolver.made.append(self)

    def resolve(self, *args: Any, **kwargs: Any) -> list[_Rdata]:
        self.calls.append((args, kwargs))
        return [_Rdata(b"open-verification=", b"abc"), _Rdata(b"\xffbad")]


@override_settings(
    ORGANIZER_CHECK_DNS_TIMEOUT_SECONDS=2, ORGANIZER_CHECK_DNS_LIFETIME_SECONDS=4
)
def test_the_lookup_uses_the_system_resolver_with_the_settings_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The real seam, not the conftest stand-in, with dnspython's resolver
    # replaced so nothing is sent.
    monkeypatch.undo()
    _Resolver.made.clear()
    monkeypatch.setattr(dns.resolver, "Resolver", _Resolver)

    strings = verification_checks._txt_strings(RECORD)

    [resolver] = _Resolver.made
    assert resolver.args == ()
    assert resolver.kwargs == {}
    assert resolver.timeout == 2  # type: ignore[attr-defined]
    assert resolver.lifetime == 4  # type: ignore[attr-defined]
    assert not hasattr(resolver, "nameservers")
    assert resolver.calls == [((RECORD, "TXT"), {"search": False})]
    # A record of several strings is one value; bytes outside ASCII are
    # replaced, so they never match a token.
    assert strings == ["open-verification=abc", "�bad"]


def test_fetch_sends_one_get_through_the_outbound_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.undo()
    sent: list[tuple[Any, ...]] = []

    def request(*args: Any, **kwargs: Any) -> Any:
        sent.append((args, kwargs))
        return page()

    monkeypatch.setattr(outbound_client, "request", request)

    verification_checks._fetch(LINK)

    assert sent == [(("GET", LINK), {})]


def test_the_module_has_no_http_code_of_its_own() -> None:
    source = Path(verification_checks.__file__).read_text()
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for name in imported:
        assert name.split(".")[0] not in {"requests", "urllib3", "httpx", "http"}
        assert name not in {"urllib.request", "socket"}


# The listings


def _one(
    verification_network: FakeNetwork, answer: Any, link: str = LINK
) -> dict[str, Any]:
    verification_network.pages[link] = answer
    state, results = check_listings([link], "example.com")
    [result] = results
    assert set(result) == RESULT_KEYS
    assert result["position"] == 1
    assert state == (
        CheckState.PASSED if result["result"] == "passed" else CheckState.FAILED
    )
    return result


def test_a_2xx_listing_passes(verification_network: FakeNetwork) -> None:
    result = _one(verification_network, page(status=204))

    assert result == {
        "position": 1,
        "result": "passed",
        "reason": "answered",
        "status": 204,
        "on_domain": True,
        "redirect_host": None,
    }


def test_a_redirect_to_a_public_host_names_only_the_host(
    verification_network: FakeNetwork,
) -> None:
    verification_network.public_hosts.add("listings.example.com")
    result = _one(
        verification_network,
        page(
            status=302,
            headers={"Location": "https://Listings.Example.com/private/path?q=1"},
        ),
    )

    assert result["result"] == "failed"
    assert result["reason"] == "redirect"
    assert result["status"] == 302
    assert result["redirect_host"] == "listings.example.com"


def test_a_relative_redirect_is_resolved_against_the_link(
    verification_network: FakeNetwork,
) -> None:
    verification_network.public_hosts.add("example.com")
    result = _one(verification_network, page(status=301, headers={"Location": "/new"}))

    assert result["redirect_host"] == "example.com"
    assert verification_network.checked == ["https://example.com/new"]


@pytest.mark.parametrize(
    "location",
    [
        "https://internal.example.com/",
        "http://example.com/",
        "https://10.0.0.1/",
        "https://user@example.com/",
        "",
        None,
    ],
)
def test_a_redirect_to_a_private_http_or_missing_target_names_no_host(
    verification_network: FakeNetwork, location: str | None
) -> None:
    verification_network.public_hosts.add("example.com")
    headers = {} if location is None else {"Location": location}
    result = _one(verification_network, page(status=307, headers=headers))

    assert result["reason"] == "redirect"
    assert result["redirect_host"] is None


def test_another_status_fails_with_it(verification_network: FakeNetwork) -> None:
    result = _one(verification_network, page(status=404))

    assert result["reason"] == "status"
    assert result["status"] == 404


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (DestinationRefused(RefusalReason.SCHEME), "not_https"),
        (DestinationRefused(RefusalReason.ADDRESS), "refused"),
        (DestinationRefused(RefusalReason.HOST), "refused"),
        (DestinationRefused(RefusalReason.PORT), "unsupported_link"),
        (DestinationRefused(RefusalReason.DNS), "dns"),
        (OutboundRequestFailed(FailureReason.TIMEOUT), "timeout"),
        (OutboundRequestFailed(FailureReason.TLS), "tls"),
        (OutboundRequestFailed(FailureReason.CONNECTION), "connection"),
        (OutboundRequestFailed(FailureReason.PROTOCOL), "protocol"),
        (ResponseTooLarge(), "too_large"),
        (ValueError("Unsupported method for the outbound client."), "refused"),
    ],
)
def test_each_client_error_has_its_reason(
    verification_network: FakeNetwork, error: Exception, reason: str
) -> None:
    result = _one(verification_network, error)

    assert result["result"] == "failed"
    assert result["reason"] == reason
    assert result["status"] is None
    assert result["redirect_host"] is None


def test_an_http_link_is_not_served_over_https(
    verification_network: FakeNetwork,
) -> None:
    result = _one(verification_network, page(), link="http://example.com/events")

    assert result["reason"] == "not_https"


@pytest.mark.parametrize(
    ("link", "domain", "on_domain"),
    [
        ("https://example.com/e", "example.com", True),
        ("https://events.Example.com/e", "example.com", True),
        ("https://notexample.com/e", "example.com", False),
        ("https://example.com.other.test/e", "example.com", False),
        ("https://example.com/e", "events.example.com", False),
        ("https://example.com/e", None, None),
    ],
)
def test_on_domain_is_the_host_or_a_subdomain(
    verification_network: FakeNetwork,
    link: str,
    domain: str | None,
    on_domain: bool | None,
) -> None:
    verification_network.pages[link] = page()

    _, [result] = check_listings([link], domain)

    assert result["on_domain"] is on_domain
    assert result["result"] == "passed"


def test_one_failed_link_fails_the_check_by_position(
    verification_network: FakeNetwork,
) -> None:
    links = [LINK, "https://example.com/other", "https://example.com/third"]
    verification_network.pages[links[0]] = page()
    verification_network.pages[links[2]] = page()

    state, results = check_listings(links, None)

    assert state == CheckState.FAILED
    assert [(r["position"], r["result"]) for r in results] == [
        (1, "passed"),
        (2, "failed"),
        (3, "passed"),
    ]


def test_no_links_runs_no_listing_check(verification_network: FakeNetwork) -> None:
    assert check_listings([], "example.com") == (None, [])
    assert verification_network.calls == 0


@pytest.mark.parametrize(
    ("result", "text"),
    [
        ({"reason": "answered", "status": 200}, "answered"),
        ({"reason": "not_https"}, "not served over https"),
        ({"reason": "redirect", "redirect_host": None}, "redirected"),
        (
            {"reason": "redirect", "redirect_host": "listings.example.com"},
            "redirected to listings.example.com",
        ),
        ({"reason": "status", "status": 404}, "answered 404"),
        ({"reason": "refused"}, "address not allowed"),
        ({"reason": "dns"}, "name not found"),
        ({"reason": "timeout"}, "timed out"),
        ({"reason": "too_large"}, "page too large to check"),
        ({"reason": "made-up"}, "unknown"),
        ({}, "unknown"),
    ],
)
def test_each_reason_has_plain_text(result: dict[str, Any], text: str) -> None:
    assert listing_reason_text(result) == text


def test_every_reason_has_text() -> None:
    for reason in ListingReason:
        assert listing_reason_text({"reason": reason.value}) != "unknown"
