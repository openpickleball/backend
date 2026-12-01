"""The VAPID key that signs web push (RFC 8292, ADR 0075 item 10).

``VAPID_PRIVATE_KEY`` (checked at startup) is the only key setting; the
public key the app subscribes with is derived from it, so the two never
disagree. With DEBUG on and no key, push is off. The key never appears in
a log line, an error, or a task argument.
"""

import base64
from functools import lru_cache

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.conf import settings


def b64url(raw: bytes) -> str:
    """Urlsafe base64 without padding, as web push writes keys."""
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64url_decode(text: str) -> bytes:
    """Decode urlsafe base64 with or without padding; ValueError otherwise."""
    if not isinstance(text, str) or not text.isascii():
        raise ValueError("Not urlsafe base64.")
    stripped = text.rstrip("=")
    if not stripped or any(not (c.isalnum() or c in "-_") for c in stripped):
        raise ValueError("Not urlsafe base64.")
    padded = stripped + "=" * (-len(stripped) % 4)
    return base64.urlsafe_b64decode(padded)


def push_enabled() -> bool:
    """True when a VAPID key and subject are set (always with DEBUG off)."""
    return bool(settings.VAPID_PRIVATE_KEY and settings.VAPID_SUBJECT)


@lru_cache(maxsize=2)
def _private_key(value: str) -> ec.EllipticCurvePrivateKey:
    raw = b64url_decode(value)
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def private_key() -> ec.EllipticCurvePrivateKey:
    """The VAPID private key. Call only while ``push_enabled()``."""
    return _private_key(settings.VAPID_PRIVATE_KEY)


def public_key() -> str | None:
    """The VAPID public key, an uncompressed P-256 point in urlsafe base64
    without padding, or None while push is off."""
    if not push_enabled():
        return None
    point = (
        private_key()
        .public_key()
        .public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )
    return b64url(point)
