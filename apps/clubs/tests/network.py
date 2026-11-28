"""A stand-in for the network the Organizer evidence checks use (#373).

The root ``conftest.py`` puts a ``FakeNetwork`` in place of the three
network seams of ``apps.clubs.verification_checks`` for every test:
``_fetch`` (an HTTP GET through the outbound client), ``_txt_strings``
(a DNS TXT lookup), and ``_public_destination`` (the client's check of a
redirect target, which resolves its name). So no test reaches a real
site or nameserver, even one that runs the check task by accident.

It answers only what a test sets. A URL is first checked by the real
client's ``validate_url``, which resolves nothing, so a link the client
would refuse (``http``, a private IP literal) is refused the same way.
Any other URL with no page set fails as a connection error, a name with
no record set has none (NXDOMAIN), and a redirect target is public only
when its host was marked public. Every call is recorded. Made-up hosts
only, under ``example.com`` and the documentation ranges.
"""

from dataclasses import dataclass, field

import dns.resolver

from apps.outbound_http import client
from apps.outbound_http.client import (
    Destination,
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    OutboundResponse,
    RefusalReason,
    ResponseHeaders,
)


def page(
    status: int = 200, body: bytes = b"", headers: dict[str, str] | None = None
) -> OutboundResponse:
    """A made-up response from the outbound client."""
    return OutboundResponse(
        status=status, headers=ResponseHeaders(headers or {}), body=body
    )


@dataclass
class FakeNetwork:
    """Made-up pages, TXT records, and public hosts, set per test."""

    pages: dict[str, OutboundResponse | Exception] = field(default_factory=dict)
    records: dict[str, list[str] | Exception] = field(default_factory=dict)
    public_hosts: set[str] = field(default_factory=set)
    fetched: list[str] = field(default_factory=list)
    looked_up: list[str] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)

    def fetch(self, url: str) -> OutboundResponse:
        self.fetched.append(url)
        client.validate_url(url)
        answer = self.pages.get(url)
        if answer is None:
            raise OutboundRequestFailed(FailureReason.CONNECTION)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def txt_strings(self, name: str) -> list[str]:
        self.looked_up.append(name)
        answer = self.records.get(name)
        if answer is None:
            raise dns.resolver.NXDOMAIN
        if isinstance(answer, Exception):
            raise answer
        return list(answer)

    def public_destination(self, url: str) -> Destination:
        self.checked.append(url)
        destination = client.validate_url(url)
        if destination.host not in self.public_hosts:
            raise DestinationRefused(RefusalReason.ADDRESS)
        return destination

    @property
    def calls(self) -> int:
        return len(self.fetched) + len(self.looked_up) + len(self.checked)
