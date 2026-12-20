"""OPEN's own check refuses a small RSA passkey that claims RS1 (RSA with
SHA-1), as it does one that claims RS256 or PS256 (issue #400). fido2 2.3
also refuses any RS1 key, but only after this check, and fido2 2.2 does
not, so the check runs here without fido2's registration step. Made-up
data only."""

from typing import Any

import pytest
from django.core.exceptions import ValidationError
from fido2.cose import RS1
from fido2.utils import websafe_encode

from apps.accounts.passkeys import AddPasskeyInput
from apps.accounts.tests.passkey_flows import (
    PWA,
    RP_ID,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.test_fix_passkey_small_rsa_key import RSAPasskey

pytestmark = pytest.mark.django_db


def test_a_small_rs1_key_is_refused_by_opens_own_check(settings: Any) -> None:
    use_passkey_settings(settings)
    passkey = RSAPasskey(rp_id=RP_ID, origin=PWA, bits=1024, algorithm=RS1)
    options = {
        "publicKey": {
            "challenge": websafe_encode(b"made-up challenge"),
            "user": {"id": websafe_encode(b"made-up handle")},
        }
    }
    form = AddPasskeyInput(user=verified_account())
    form.cleaned_data = {"credential": passkey.register(options)}

    with pytest.raises(ValidationError) as refused:
        form.clean_credential()

    assert refused.value.code == "incorrect_code"
