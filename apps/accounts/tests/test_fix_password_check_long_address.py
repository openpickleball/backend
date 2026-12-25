"""The sign-up password check compares only an address that could be one
(#401).

An Account's address holds at most 254 characters once normalized. A
longer one can never be an Account's, so the password is not compared
with it, as with any other malformed address.
"""

from typing import Any

import pytest

from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession

pytestmark = pytest.mark.django_db

PASSWORD = "quillfeather"
DOMAIN = "@example.org"
TOO_SIMILAR = {
    "message": "The password is too similar to the email address.",
    "code": "password_too_similar",
    "param": "password",
}


def _address(length: int) -> str:
    """A made-up address of ``length`` characters that holds the password."""
    return f"{PASSWORD}.".ljust(length - len(DOMAIN), "k") + DOMAIN


def _errors(base: str, email: str) -> list[dict[str, Any]]:
    response = HeadlessSession(base).password_check(email=email, password=PASSWORD)
    errors: list[dict[str, Any]] = response.json().get("errors", [])
    assert response.status_code == (400 if errors else 200)
    return errors


@pytest.mark.parametrize("base", [APP, BROWSER])
@pytest.mark.parametrize(
    "email",
    [
        pytest.param(_address(254), id="the longest address"),
        pytest.param(" " * 300 + _address(254), id="spaces do not count"),
    ],
)
def test_the_longest_address_is_compared(base: str, email: str) -> None:
    assert _errors(base, email) == [TOO_SIMILAR]


@pytest.mark.parametrize("base", [APP, BROWSER])
@pytest.mark.parametrize(
    "email",
    [
        pytest.param(_address(255), id="one character over"),
        pytest.param(_address(5_000), id="far over"),
        # 254 characters as sent, and 255 once normalized: U+FB00 is "ff".
        pytest.param("\ufb00" + _address(253), id="over once normalized"),
    ],
)
def test_a_longer_address_is_not_compared(base: str, email: str) -> None:
    assert _errors(base, email) == []
