"""A passkey with an RSA public key under 2048 bits is refused when added
with allauth's 400 ``incorrect_code``, and nothing is stored: 2048 bits is
NIST's minimum for RSA, and fido2 verifies with any size. The size is the
modulus's own, whatever bytes or key type the credential claims. A 2048-bit
key still registers and signs in (issue #400). Made-up data only."""

from dataclasses import dataclass
from functools import cache
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fido2.cose import PS256, RS256, CoseKey

from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    PWA,
    RP_ID,
    add,
    added,
    changes,
    error_codes,
    new_passkey,
    passkeys,
    request_options,
    signed_in,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.webauthn import SoftwarePasskey

pytestmark = pytest.mark.django_db

ALGORITHMS = [RS256, PS256]
_KEY_TYPE = 1
_MODULUS = -1
_ELLIPTIC = 2


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


@cache
def _rsa_key(bits: int) -> rsa.RSAPrivateKey:
    """A made-up key whose modulus is exactly ``bits`` long."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    assert key.public_key().public_numbers().n.bit_length() == bits
    return key


@dataclass
class RSAPasskey(SoftwarePasskey):
    """A made-up RSA credential. ``members`` replaces members of the COSE
    key it registers."""

    bits: int = 2048
    algorithm: type[CoseKey] = RS256
    members: dict[int, Any] | None = None

    def _cose_key(self) -> CoseKey:
        cose = self.algorithm.from_cryptography_key(_rsa_key(self.bits).public_key())
        cose.update(self.members or {})
        return cose

    def _sign(self, message: bytes) -> bytes:
        scheme: padding.AsymmetricPadding = padding.PKCS1v15()
        if self.algorithm is PS256:
            scheme = padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.MAX_LENGTH,
            )
        return _rsa_key(self.bits).sign(message, scheme, hashes.SHA256())


def _rsa_passkey(
    bits: int,
    algorithm: type[CoseKey] = RS256,
    members: dict[int, Any] | None = None,
) -> RSAPasskey:
    return RSAPasskey(
        rp_id=RP_ID, origin=PWA, bits=bits, algorithm=algorithm, members=members
    )


def _assert_not_added(passkey: SoftwarePasskey, base: str = BROWSER) -> None:
    account = verified_account()

    response = add(signed_in(base, account), passkey)

    assert response.status_code == 400
    assert error_codes(response) == ["incorrect_code"]
    assert passkeys(account) == []
    assert changes(account) == []


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
@pytest.mark.parametrize("algorithm", ALGORITHMS)
@pytest.mark.parametrize("bits", [1024, 2047])
def test_a_small_rsa_key_is_not_added(
    base: str, algorithm: type[CoseKey], bits: int
) -> None:
    _assert_not_added(_rsa_passkey(bits, algorithm), base)


def test_leading_zero_bytes_do_not_make_a_small_rsa_key_large_enough() -> None:
    modulus = _rsa_key(1024).public_key().public_numbers().n
    padded = {_MODULUS: modulus.to_bytes(256, "big")}

    _assert_not_added(_rsa_passkey(1024, members=padded))


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_a_small_rsa_key_labeled_elliptic_is_not_added(
    algorithm: type[CoseKey],
) -> None:
    """fido2 picks RSA by the algorithm and never reads the key type."""
    _assert_not_added(_rsa_passkey(1024, algorithm, {_KEY_TYPE: _ELLIPTIC}))


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_a_2048_bit_rsa_key_is_added_and_signs_in(algorithm: type[CoseKey]) -> None:
    account = verified_account()
    passkey = _rsa_passkey(2048, algorithm)
    added(BROWSER, account, passkey)
    session = HeadlessSession(BROWSER)

    credential = passkey.sign_in(request_options(session, LOGIN_PATH))
    response = session.post(LOGIN_PATH, {"credential": credential})

    assert response.status_code == 200
    assert len(passkeys(account)) == 1


def test_an_elliptic_curve_key_is_still_added() -> None:
    account = verified_account()

    added(BROWSER, account, new_passkey())

    assert len(passkeys(account)) == 1
