"""Sending web push (issue #369, ADR 0075 items 8 to 11).

A push carries JSON with ``kind`` and ``url`` only (``payload_for``),
encrypted for the device with the ``aes128gcm`` content coding (RFC 8291,
through ``http_ece``, with a new sender key and salt each time), and
signed with the VAPID key (RFC 8292: an ES256 JWT for the endpoint's
origin, through ``pyjwt``). It goes through the outbound client
(``apps/outbound_http``, ADR 0065) only, to a host on the push service
allowlist, checked again before every send.

``deliver`` sends one push and says what to do next: a 2xx is sent, a
404 or 410 means the subscription is gone, a network error (a failed
name lookup included), timeout,
429, or 5xx may pass and is retried, and anything else drops the push.
Log lines hold row ids, the outbound reason code, and the status code
only: never the endpoint, its host, a key, or the payload.
"""

import email.utils
import json
import logging
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

import http_ece
import jwt
from celery.exceptions import SoftTimeLimitExceeded
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings

from apps.notifications.models import NotificationKind
from apps.notifications.subscriptions import host_allowed
from apps.notifications.vapid import b64url_decode, private_key, public_key
from apps.outbound_http.client import (
    DestinationRefused,
    OutboundHTTPError,
    OutboundRequestFailed,
    OutboundResponse,
    RefusalReason,
    count_refusal,
    request,
    validate_url,
)
from config import service_calls
from config.service_calls import Result, Service

if TYPE_CHECKING:
    from apps.notifications.models import Notification, PushSubscription

logger = logging.getLogger(__name__)

# A push not delivered within a day is dropped by the push service, and a
# later push with the same Topic replaces one not yet delivered.
TTL_SECONDS = 86400
TOPIC = "open-notices"
URGENCY = "normal"
# The VAPID JWT's lifetime (RFC 8292 allows at most 24 hours).
VAPID_LIFETIME = timedelta(hours=12)
# The kind of a push that groups several notifications.
GROUPED_KIND = "notifications"
NOTIFICATIONS_URL = "/notifications"
# Retries: the wait grows from RETRY_BASE_SECONDS, with jitter, and a
# Retry-After is honored, all capped so a countdown stays well under the
# broker's one-hour visibility timeout.
MAX_RETRIES = 3
RETRY_BASE_SECONDS = 30
MAX_RETRY_COUNTDOWN = 900


class Outcome(StrEnum):
    """What one push attempt came to."""

    SENT = "sent"
    GONE = "gone"
    RETRY = "retry"
    DROPPED = "dropped"


@dataclass(frozen=True)
class Attempt:
    """One push attempt: its outcome, and what the log and retry need."""

    outcome: Outcome
    status: int | None = None
    reason: str | None = None
    retry_after: str | None = None


def _post(url: str, headers: dict[str, str], body: bytes) -> OutboundResponse:
    """POST through the outbound client (a seam tests replace)."""
    return request("POST", url, headers=headers, body=body)


def payload_for(notifications: "list[Notification]") -> dict[str, str]:
    """The push for one Account's notifications from one event.

    One notification names its kind and the page to open; several are
    grouped into one push that opens the notification list.
    """
    if len(notifications) != 1:
        return {"kind": GROUPED_KIND, "url": NOTIFICATIONS_URL}
    [notification] = notifications
    if notification.kind == NotificationKind.DATA_EXPORT_READY or (
        notification.match is None
    ):
        return {"kind": str(notification.kind), "url": NOTIFICATIONS_URL}
    return {
        "kind": str(notification.kind),
        "url": f"/matches/{notification.match.public_code}",
    }


def encrypt(
    payload: bytes,
    *,
    p256dh: str,
    auth: str,
    salt: bytes | None = None,
    sender: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """``payload`` encrypted for the device (RFC 8291, ``aes128gcm``).

    A new sender key and salt are made for each push; ``salt`` and
    ``sender`` are for the RFC's test vector only.
    """
    return http_ece.encrypt(
        payload,
        salt=salt,
        private_key=sender or ec.generate_private_key(ec.SECP256R1()),
        dh=b64url_decode(p256dh),
        auth_secret=b64url_decode(auth),
        version="aes128gcm",
    )


def vapid_authorization(endpoint: str, *, now: datetime) -> str:
    """The ``Authorization`` value for a push to ``endpoint`` (RFC 8292)."""
    destination = validate_url(endpoint)
    origin = f"https://{destination.host_header}"
    token = jwt.encode(
        {
            "aud": origin,
            "exp": int((now + VAPID_LIFETIME).timestamp()),
            "sub": settings.VAPID_SUBJECT,
        },
        private_key(),
        algorithm="ES256",
    )
    return f"vapid t={token}, k={public_key()}"


def _result(status: int) -> Result:
    """How a push went, for the Services tab (#820). A subscription that is
    gone is a normal answer."""
    if status in (404, 410):
        return Result.SUCCESS
    return service_calls.result_of_status(status)


def _counted_post(url: str, headers: dict[str, str], body: bytes) -> OutboundResponse:
    """``_post``, counted for all push services as one."""
    began = service_calls.clock()
    failure: OutboundHTTPError | SoftTimeLimitExceeded | None = None
    try:
        response = _post(url, headers, body)
    except (OutboundHTTPError, SoftTimeLimitExceeded) as error:
        failure = error
    took = service_calls.clock() - began
    if failure is not None:
        result = (
            Result.TIMEOUT
            if isinstance(failure, SoftTimeLimitExceeded)
            else service_calls.result_of_outbound_error(failure)
        )
        service_calls.record_at_end(Service.PUSH, result, took)
        raise failure
    service_calls.record_at_end(Service.PUSH, _result(response.status), took)
    return response


def deliver(
    subscription: "PushSubscription", payload: dict[str, str], *, now: datetime
) -> Attempt:
    """Send one push to ``subscription``. Raises nothing the caller must
    catch: every failure is an ``Attempt``."""
    endpoint = subscription.endpoint
    try:
        try:
            destination = validate_url(endpoint)
        except DestinationRefused as refused:
            # Only here: the except below also sees what ``request`` refused,
            # which has counted it.
            count_refusal(refused)
            raise
        if not host_allowed(destination.host):
            return Attempt(Outcome.DROPPED, reason="host")
        headers = {
            "Authorization": vapid_authorization(endpoint, now=now),
            "TTL": str(TTL_SECONDS),
            "Urgency": URGENCY,
            "Topic": TOPIC,
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
        }
        body = encrypt(
            json.dumps(payload, separators=(",", ":")).encode(),
            p256dh=subscription.p256dh,
            auth=subscription.auth,
        )
        response = _counted_post(endpoint, headers, body)
    except DestinationRefused as error:
        # A resolver failure is a network error that may pass; a refused
        # address, host, scheme, or port will not.
        if error.reason == RefusalReason.DNS:
            return Attempt(Outcome.RETRY, reason=str(error.reason))
        return Attempt(Outcome.DROPPED, reason=str(error.reason))
    except OutboundRequestFailed as error:
        return Attempt(Outcome.RETRY, reason=str(error.reason))
    except OutboundHTTPError as error:
        return Attempt(Outcome.DROPPED, reason=type(error).__name__)
    except (ValueError, http_ece.ECEException) as error:
        return Attempt(Outcome.DROPPED, reason=type(error).__name__)
    status = response.status
    if 200 <= status < 300:
        return Attempt(Outcome.SENT, status=status)
    if status in (404, 410):
        return Attempt(Outcome.GONE, status=status)
    if status == 429 or status >= 500:
        return Attempt(
            Outcome.RETRY,
            status=status,
            retry_after=response.headers.get("Retry-After"),
        )
    return Attempt(Outcome.DROPPED, status=status)


def retry_countdown(retries: int, retry_after: str | None) -> int:
    """Seconds before retry number ``retries + 1``: a growing wait with
    jitter, at least the push service's Retry-After, at most
    ``MAX_RETRY_COUNTDOWN``."""
    base = RETRY_BASE_SECONDS << retries
    wait = base + random.randint(0, RETRY_BASE_SECONDS)  # noqa: S311 - retry jitter, not a secret
    asked = _retry_after_seconds(retry_after)
    if asked is not None:
        wait = max(wait, asked)
    return min(wait, MAX_RETRY_COUNTDOWN)


def _retry_after_seconds(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return int(value[:7])
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0, int((when - datetime.now(UTC)).total_seconds()))
