"""A stand-in for the web push services (issue #369, ADR 0075).

The root ``conftest.py`` puts a ``FakePushService`` in place of the two
network seams of web push for every test: ``subscriptions._public_destination``
(the outbound client's registration check, which resolves the host) and
``push._post`` (the POST through the outbound client). So no test reaches
a real push service or nameserver, even one that sends a push by accident.

A URL is first checked by the real client's ``validate_url``, which
resolves nothing, so a URL the client would refuse is refused the same
way. A host is public unless a test lists it in ``private_hosts``. Every
POST is recorded and answered with the next status a test queued in
``answers`` (an int or an exception), or 201. Made-up endpoints only.
"""

from dataclasses import dataclass, field

from apps.outbound_http import client
from apps.outbound_http.client import (
    Destination,
    DestinationRefused,
    OutboundResponse,
    RefusalReason,
    ResponseHeaders,
)


@dataclass(frozen=True)
class Sent:
    """One POST the push code made."""

    url: str
    headers: dict[str, str]
    body: bytes


@dataclass
class FakePushService:
    """Made-up push services, answering what a test sets."""

    answers: list[int | Exception | OutboundResponse] = field(default_factory=list)
    private_hosts: set[str] = field(default_factory=set)
    sent: list[Sent] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)

    def public_destination(self, url: str) -> Destination:
        self.checked.append(url)
        destination = client.validate_url(url)
        if destination.host in self.private_hosts:
            raise DestinationRefused(RefusalReason.ADDRESS)
        return destination

    def post(self, url: str, headers: dict[str, str], body: bytes) -> OutboundResponse:
        client.validate_url(url)
        self.sent.append(Sent(url, dict(headers), body))
        answer = self.answers.pop(0) if self.answers else 201
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, OutboundResponse):
            return answer
        return OutboundResponse(status=answer, headers=ResponseHeaders({}), body=b"")
