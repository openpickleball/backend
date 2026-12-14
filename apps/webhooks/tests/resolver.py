"""A stand-in for the webhook URL check's name lookup (#84).

The root ``conftest.py`` puts a ``FakeResolver`` in place of
``services._public_destination`` for every test, so no test asks a real
nameserver. A URL is first checked by the real client's ``validate_url``,
which resolves nothing; a name is public unless a test lists it in
``refused_hosts``. ``checked`` records every URL that would have been
resolved.
"""

from dataclasses import dataclass, field

from django.db import connection

from apps.outbound_http import client
from apps.outbound_http.client import Destination, DestinationRefused, RefusalReason


def uncounted() -> None:
    """A ``before_lookup`` for a test of the service, with no throttle."""


@dataclass
class FakeResolver:
    """Made-up name lookups, answering what a test sets."""

    refused_hosts: dict[str, RefusalReason] = field(default_factory=dict)
    checked: list[str] = field(default_factory=list)
    # The savepoints open at each check. A test runs in one transaction of
    # its own, so a check outside every other atomic block reads 0.
    depths: list[int] = field(default_factory=list)

    def public_destination(self, url: str) -> Destination:
        self.checked.append(url)
        self.depths.append(len(connection.savepoint_ids))
        destination = client.validate_url(url, allow_sandbox_receiver=True)
        if reason := self.refused_hosts.get(destination.host):
            raise DestinationRefused(reason)
        return destination
