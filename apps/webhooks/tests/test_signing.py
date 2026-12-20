"""Signing one webhook request (#86, ADR 0136). Made-up data only."""

import base64
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from django.conf import settings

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


# The code partners copy from docs/partners/webhooks.md


def _documented_verify() -> Callable[[str, Mapping[str, str], bytes], Any]:
    """``verify`` exactly as the partner docs print it."""
    text = (settings.BASE_DIR / "docs" / "partners" / "webhooks.md").read_text()
    [code] = [
        block
        for block in re.findall(r"```python\n(.*?)```", text, flags=re.DOTALL)
        if "def verify(" in block
    ]
    namespace: dict[str, Any] = {}
    exec(code, namespace)  # noqa: S102 - runs this repository's own document
    verify: Callable[[str, Mapping[str, str], bytes], Any] = namespace["verify"]
    return verify


def _now() -> datetime:
    return datetime.now(UTC)


def test_the_documented_code_accepts_what_open_sends() -> None:
    signed = _signed(ONE, at=_now())

    assert _documented_verify()(ONE, signed.headers, signed.body) == PAYLOAD


@pytest.mark.parametrize("held", [ONE, TWO])
def test_the_documented_code_accepts_either_secret_of_a_rotation(held: str) -> None:
    signed = _signed(TWO, ONE, at=_now())

    assert _documented_verify()(held, signed.headers, signed.body) == PAYLOAD


@pytest.mark.parametrize(
    "change",
    [
        {"body": b'{"name":"\xc3\xa9","rating":5.5}'},
        {"webhook-id": "0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a12"},
        {"webhook-signature": ""},
        {"webhook-signature": "v1,"},
        {"webhook-signature": ONE_SIGNATURE},
        {"webhook-timestamp": ""},
        {"secret": TWO},
    ],
)
def test_the_documented_code_refuses_anything_else(change: dict[str, Any]) -> None:
    signed = _signed(ONE, at=_now())
    changed = {**signed.headers, "secret": ONE, "body": signed.body, **change}
    secret, body = changed.pop("secret"), changed.pop("body")

    with pytest.raises(ValueError, match=r"No signature matches"):
        _documented_verify()(secret, changed, body)


def test_the_documented_code_refuses_another_timestamp() -> None:
    now = _now()
    signed = _signed(ONE, at=now)
    other = {"webhook-timestamp": str(int(now.timestamp()) - 1)}

    with pytest.raises(ValueError, match=r"No signature matches"):
        _documented_verify()(ONE, {**signed.headers, **other}, signed.body)


@pytest.mark.parametrize("minutes", [-6, 6])
def test_the_documented_code_refuses_a_request_sent_again_later(minutes: int) -> None:
    signed = _signed(ONE, at=_now() + timedelta(minutes=minutes))

    with pytest.raises(ValueError, match="too far from now"):
        _documented_verify()(ONE, signed.headers, signed.body)


def test_the_documented_numbers_are_the_settings() -> None:
    text = (settings.BASE_DIR / "docs" / "partners" / "webhooks.md").read_text()

    assert "OPEN tries an event up to 8 times by default." in text
    assert settings.WEBHOOK_MAX_ATTEMPTS == 8
    assert settings.WEBHOOK_SEND_WINDOW_HOURS == 72
    assert settings.WEBHOOK_REST_MAX_SECONDS == 30 * 60
    assert settings.WEBHOOK_APPLICATION_SECONDS_PER_MINUTE == 30
    assert settings.WEBHOOK_EVENT_RETENTION_DAYS == 30
    assert (
        settings.OUTBOUND_HTTP_CONNECT_TIMEOUT_SECONDS,
        settings.OUTBOUND_HTTP_READ_TIMEOUT_SECONDS,
        settings.OUTBOUND_HTTP_TOTAL_TIMEOUT_SECONDS,
    ) == (3, 5, 15)
