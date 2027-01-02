"""A stand-in for the hosts of client ID metadata documents (issue #943).

The root ``conftest.py`` puts it in place of the one request a document is
read with, for every test. Made-up data only.
"""

import json
from typing import Any

from django.db import connection

from apps.outbound_http.client import (
    DestinationRefused,
    OutboundResponse,
    RefusalReason,
    ResponseHeaders,
)

ADDRESS = "https://assistant.example.com/oauth/client.json"
RETURN_ADDRESS = "https://assistant.example.com/oauth/callback"


def document(address: str = ADDRESS, **changes: Any) -> dict[str, Any]:
    """A metadata document OPEN accepts, as its author publishes it. A
    change to None leaves the field out."""
    fields = {
        "client_id": address,
        "client_name": "Made-up Assistant",
        "redirect_uris": [RETURN_ADDRESS],
        "grant_types": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_method": "none",
        **changes,
    }
    return {name: value for name, value in fields.items() if value is not None}


class FakeDocumentHost:
    """Answers the addresses a test publishes at, and refuses any other, as
    an address that does not resolve."""

    def __init__(self) -> None:
        self.answers: dict[str, OutboundResponse | Exception] = {}
        self.asked: list[str] = []
        self.in_transaction: list[bool] = []

    def publish(
        self,
        fields: Any = None,
        *,
        address: str = ADDRESS,
        status: int = 200,
        body: bytes | None = None,
    ) -> None:
        """Serve ``fields``, or ``body`` as it is, at ``address``."""
        if body is None:
            sent = document(address) if fields is None else fields
            body = json.dumps(sent).encode()
        self.answers[address] = OutboundResponse(
            status=status, headers=ResponseHeaders({}), body=body
        )

    def fail(self, error: Exception, *, address: str = ADDRESS) -> None:
        self.answers[address] = error

    def get(self, address: str) -> OutboundResponse:
        self.asked.append(address)
        self.in_transaction.append(connection.in_atomic_block)
        answer = self.answers.get(address, DestinationRefused(RefusalReason.DNS))
        if isinstance(answer, Exception):
            raise answer
        return answer
