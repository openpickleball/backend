"""The documented signature check must refuse any made-up header (#86).

A ``webhook-timestamp`` of 400 digits raised ``OverflowError`` from the code
partners copy, not the ``ValueError`` it says it raises, so anyone could make
a receiver fail with an error it does not handle. The code is read from
``docs/partners/webhooks.md``. Made-up data only.
"""

import re
from typing import Any

import pytest
from django.conf import settings

SECRET = "whsec_bWFkZS11cC1zaWduaW5nLXNlY3JldC0wMDAwMDAwMQ=="


def _verify() -> Any:
    text = (settings.BASE_DIR / "docs" / "partners" / "webhooks.md").read_text()
    [code] = [
        block
        for block in re.findall(r"```python\n(.*?)```", text, flags=re.DOTALL)
        if "def verify(" in block
    ]
    namespace: dict[str, Any] = {}
    exec(code, namespace)  # noqa: S102 - runs this repository's own document
    return namespace["verify"]


@pytest.mark.parametrize(
    "timestamp",
    ["9" * 400, "-" + "9" * 400, "9" * 5000, "nan", "inf", "1e400", "", "١"],
)
def test_a_made_up_timestamp_is_a_value_error(timestamp: str) -> None:
    headers = {
        "webhook-id": "0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a12",
        "webhook-timestamp": timestamp,
        "webhook-signature": "v1,AAAA",
    }

    with pytest.raises(ValueError):  # noqa: PT011
        _verify()(SECRET, headers, b"{}")


@pytest.mark.parametrize("signature", ["", " ", "v1", "v1,é", "v1,\udcff"])
def test_a_made_up_signature_is_a_value_error(signature: str) -> None:
    import time

    headers = {
        "webhook-id": "0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a12",
        "webhook-timestamp": str(int(time.time())),
        "webhook-signature": signature,
    }

    with pytest.raises(ValueError):  # noqa: PT011
        _verify()(SECRET, headers, b"{}")
