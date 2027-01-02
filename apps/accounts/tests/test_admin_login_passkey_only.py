"""The admin's login page with ``ADMIN_REQUIRE_PASSKEY`` on (issue #979, ADR
0158).

It offers a passkey and never a code, and says how to add a passkey. The
password step stays, for a passkey the browser does not list for a login. With
the setting off the page is the one from before. The script has no test runner
here, so its source is checked, as in ``test_admin_login_passkey.py``; the page
is driven by hand in a browser. Made-up data only.
"""

import re
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.admin import age_mfa_steps, verified_account
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    stored_passkey,
    use_passkey_settings,
)
from apps.accounts.tests.test_admin_login_passkey import (
    SCRIPT,
    _offers_code,
    _offers_passkey,
)

pytestmark = pytest.mark.django_db

on_and_off = pytest.mark.parametrize("required", [True, False], ids=["on", "off"])
WAY_TO_ADD_ONE = "Add one in the OPEN app"


@pytest.fixture
def required() -> bool:
    return True


@pytest.fixture(autouse=True)
def _settings(settings: Any, required: bool) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = ADMIN_ORIGIN
    settings.ADMIN_REQUIRE_PASSKEY = required


def _page(client: Client) -> str:
    response = client.get(reverse("admin:login"))
    assert response.status_code == 200
    return str(response.content.decode())


@on_and_off
def test_the_login_page_says_how_to_add_a_passkey(
    client: Client, required: bool
) -> None:
    page = _page(client)

    assert _offers_passkey(page)
    assert not _offers_code(page)
    # The password step stays either way.
    assert 'id="open-admin-password"' in page
    assert ("data-passkey-only" in page) is required
    assert (WAY_TO_ADD_ONE in page) is required


@on_and_off
def test_the_page_that_confirms_offers_no_code(client: Client, required: bool) -> None:
    staff = verified_account(is_staff=True)
    stored_passkey(staff)
    enroll_totp(staff)
    client.force_login(staff)
    age_mfa_steps(client.session, 10**6)

    page = _page(client)

    assert 'data-mode="code"' in page
    assert _offers_passkey(page)
    assert _offers_code(page) is not required
    assert ("authenticator app" in page) is not required
    assert ("recovery code" in page) is not required
    assert ("data-passkey-only" in page) is required


# The script.


def _messages(name: str) -> dict[str, str]:
    """The fixed messages of one object in the script, by key."""
    source = SCRIPT.read_text()
    start = source.index(f"const {name} = {{")
    block = source[start : source.index("\n};", start)]
    return {
        key: text
        for key, text in re.findall(r'^  (\w+):\s*"([^"]*)"', block, re.MULTILINE)
    }


def test_no_passkey_only_message_says_to_use_a_code() -> None:
    general = _messages("MESSAGES")
    only = _messages("PASSKEY_ONLY_MESSAGES")

    with_code = {key for key, text in general.items() if "code" in text}
    assert with_code == {"code", "passkey", "cancelled", "unsupported"}
    # "code" answers a typed code, which the page never asks for then.
    assert only.keys() == (with_code - {"code"}) | {"needed"}
    assert not [key for key, text in only.items() if "code" in text]
    assert "PIN" in only["cancelled"]


def test_the_script_tells_who_has_no_passkey_how_to_add_one() -> None:
    needed = _messages("PASSKEY_ONLY_MESSAGES")["needed"]

    assert "passkey" in needed
    assert WAY_TO_ADD_ONE in needed
    assert 'showError("needed")' in SCRIPT.read_text()


def test_the_script_never_shows_the_code_row_then() -> None:
    source = SCRIPT.read_text()
    start = source.index("function showSecondStep")
    step = source[start : source.index("\n}", start)]

    assert "form.dataset.passkeyOnly" in source
    # It answers before it changes anything on the page.
    assert step.index('showError("needed")') < step.index("mode =")
    # The help about the password step goes with that step.
    assert '"open-admin-passkey-help"' in step
    assert re.search(r"const takesCode =\s*!passkeyOnly &&", step)
