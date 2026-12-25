"""Signing webhook requests (#86, ADR 0136).

The Standard Webhooks scheme for a shared secret, so a partner can check
an event with a public library. Three headers: ``webhook-id`` (the event
ID, the same on every try), ``webhook-timestamp`` (Unix seconds of this
try), and ``webhook-signature``: ``v1,`` and the base64 HMAC-SHA256 of
``{id}.{timestamp}.{body}``, once per secret, with spaces between. The key
is the bytes behind the secret's ``whsec_`` prefix, in standard base64.

Never log what is made here: the body can hold a player's rating.
"""

import base64
import hashlib
import hmac
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from apps.webhooks.models import SECRET_PREFIX

# A generic client name: no contact detail, host, or version.
USER_AGENT: Final = "OPEN-webhooks"


@dataclass(frozen=True)
class SignedRequest:
    """The body and the headers of one try. The repr shows neither."""

    body: bytes = field(repr=False)
    headers: dict[str, str] = field(repr=False)


def signed_request(
    event_id: UUID, payload: Mapping[str, Any], secrets: Iterable[str], *, at: datetime
) -> SignedRequest:
    """``payload`` as compact UTF-8 JSON, signed ``at`` this time with each
    of ``secrets`` (``services.signing_secrets``, newest first). The same
    payload gives the same bytes on every try."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    timestamp = str(int(at.timestamp()))
    signed = f"{event_id}.{timestamp}.".encode() + body
    return SignedRequest(
        body=body,
        headers={
            "content-type": "application/json",
            "user-agent": USER_AGENT,
            "webhook-id": str(event_id),
            "webhook-timestamp": timestamp,
            "webhook-signature": " ".join(
                _signature(secret, signed) for secret in secrets
            ),
        },
    )


def _signature(secret: str, signed: bytes) -> str:
    key = base64.b64decode(secret.removeprefix(SECRET_PREFIX), validate=True)
    digest = hmac.new(key, signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode("ascii")
