"""allauth's phone number routes are not served (#978).

OPEN stores no phone number (ADR 0009), so each of these paths is a 404 on
both headless clients, whatever the method, signed out or signed in.
Made-up data only.
"""

import pytest

from apps.accounts.openapi import open_schema
from apps.accounts.tests.admin import verified_account
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession

pytestmark = pytest.mark.django_db

PHONE_ROUTES = ["account/phone", "auth/phone/verify", "auth/phone/verify/resend"]
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
CLIENTS = pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])


def _answers(session: HeadlessSession) -> dict[tuple[str, str], int]:
    """The status of every method on every phone route."""
    # A server error is an answer to compare here, not an exception.
    session.client.raise_request_exception = False
    # A phone number from the range kept for made-up numbers.
    body = '{"phone": "+15555550123", "code": "123456"}'
    return {
        (method, route): session.client.generic(
            method,
            f"{session.base}/{route}",
            body,
            content_type="application/json",
            headers=session._headers(),
        ).status_code
        for route in PHONE_ROUTES
        for method in METHODS
    }


def _all_404() -> dict[tuple[str, str], int]:
    return {(method, route): 404 for route in PHONE_ROUTES for method in METHODS}


@CLIENTS
def test_signed_out_every_phone_route_is_a_404(base: str) -> None:
    assert _answers(HeadlessSession(base)) == _all_404()


@CLIENTS
def test_signed_in_every_phone_route_is_a_404(base: str) -> None:
    session = HeadlessSession(base)
    assert session.login(verified_account().email).status_code == 200

    answers = _answers(session)

    assert answers == _all_404()
    # The session is signed in, so the 404 does not come from signing out.
    assert session.get("account/email").status_code == 200


def test_the_account_api_document_has_no_phone_path() -> None:
    assert not [path for path in open_schema()["paths"] if "phone" in path]
