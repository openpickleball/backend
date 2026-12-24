"""Email normalization stays quick for text of any length (#401).

NFKC takes far longer for some long text than for ordinary text of the
same length. An address holds at most 254 characters, so text far over
that is refused without being normalized, and every other address
normalizes as before. The times are CPU time with a wide margin.
"""

import time

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.validators import (
    is_canonical_email,
    normalize_email_address,
    normalized_email_errors,
    validate_normalized_email,
)

# Two combining marks that normalization has to put in order.
LONG_TEXT = "\u0315\u0300" * 30_000
LONG_ADDRESS = f"{LONG_TEXT}@example.org"
MAX_SECONDS = 1.0


def test_long_text_is_normalized_quickly() -> None:
    started = time.process_time()

    normalized = normalize_email_address(LONG_ADDRESS)

    assert time.process_time() - started < MAX_SECONDS
    codes = [error.code for error in normalized_email_errors(normalized)]
    assert "email_too_long" in codes


def test_a_long_address_is_refused_quickly() -> None:
    started = time.process_time()

    with pytest.raises(ValidationError):
        validate_normalized_email(LONG_ADDRESS)

    assert time.process_time() - started < MAX_SECONDS
    assert not is_canonical_email(LONG_ADDRESS)


@pytest.mark.django_db
@pytest.mark.parametrize("base", [APP, BROWSER])
def test_the_password_check_is_quick_with_a_long_address(base: str) -> None:
    session = HeadlessSession(base)
    started = time.process_time()

    response = session.password_check(email=LONG_ADDRESS)

    assert time.process_time() - started < MAX_SECONDS
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("sam@example.org", "sam@example.org"),
        (" Sam@Example.ORG\n", "sam@example.org"),
        # Fullwidth letters, and the ideographic space around them.
        ("\u3000\uff33\uff41\uff4d@example.org\u3000", "sam@example.org"),
        # A letter and a separate accent become one letter.
        ("jo\u0308rg@example.org", "j\u00f6rg@example.org"),
        # One character that becomes two.
        ("\ufb00@example.org", "ff@example.org"),
        (" " * 5_000 + "Sam@example.org", "sam@example.org"),
        ("Sam@example.org" + "\u00a0" * 5_000, "sam@example.org"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_other_addresses_normalize_as_before(raw: str, stored: str) -> None:
    assert normalize_email_address(raw) == stored
