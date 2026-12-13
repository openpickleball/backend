"""Signing one webhook request (#86, ADR 0136). Made-up data only."""

import base64
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from apps.webhooks.models import generate_secret
from apps.webhooks.signing import SignedRequest, signed_request

EVENT_ID = UUID("0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a11")
AT = datetime.fromtimestamp(1797152400.9, UTC)
PAYLOAD: dict[str, Any] = {"name": "é", "rating": 3.5}


def _secret(key: bytes) -> str:
    return "whsec_" + base64.b64encode(key).decode("ascii")


# The signatures below were made with the public ``standardwebhooks``
# library, not with OPEN's code. The second key's base64 holds "+" and
# "/", which a urlsafe decoder would drop or refuse.
ONE = _secret(b"made-up key one, thirty-two byte")
ONE_SIGNATURE = "v1,PP6RsSAWPHS2YhukD6P7CUpposaI1zWAMV3+VulSLcU="
TWO = _secret(b"\xfb\xff" * 16)
TWO_SIGNATURE = "v1,BM7MtSJWRxNMPytLtrcEvqD3/SsfEWgBZfPUkyr50PY="


def _signed(*secrets: str, at: datetime = AT) -> SignedRequest:
    return signed_request(EVENT_ID, PAYLOAD, secrets, at=at)


@pytest.mark.parametrize(
    ("secret", "signature"), [(ONE, ONE_SIGNATURE), (TWO, TWO_SIGNATURE)]
)
def test_the_signature_is_the_one_the_public_library_makes(
    secret: str, signature: str
) -> None:
    signed = _signed(secret)

    assert signed.body == '{"name":"é","rating":3.5}'.encode()
    assert signed.headers == {
        "content-type": "application/json",
        "user-agent": "OPEN-webhooks",
        "webhook-id": str(EVENT_ID),
        # Whole seconds, and the ones that were signed.
        "webhook-timestamp": "1797152400",
        "webhook-signature": signature,
    }


def test_two_secrets_give_two_signatures_in_their_order() -> None:
    signed = _signed(TWO, ONE)

    assert signed.headers["webhook-signature"] == f"{TWO_SIGNATURE} {ONE_SIGNATURE}"


def test_a_later_try_signs_its_own_time_and_the_same_body() -> None:
    first = _signed(ONE)
    later = _signed(ONE, at=datetime.fromtimestamp(1797152460, UTC))

    assert later.body == first.body
    assert later.headers["webhook-id"] == first.headers["webhook-id"]
    assert later.headers["webhook-timestamp"] == "1797152460"
    assert later.headers["webhook-signature"] != first.headers["webhook-signature"]


def test_a_signed_request_shows_nothing_in_its_repr() -> None:
    secret = generate_secret()
    signed = signed_request(EVENT_ID, PAYLOAD, [secret], at=AT)

    shown = repr(signed)
    assert secret not in shown
    assert signed.headers["webhook-signature"] not in shown
    assert "rating" not in shown
