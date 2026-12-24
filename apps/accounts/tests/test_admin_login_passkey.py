"""The admin's login page offers a passkey (issue #466, ADR 0158).

With ``ADMIN_WEBAUTHN_ORIGIN`` set, the page offers a passkey login, and to
a signed-in staff member whichever of a passkey and a code the Account has.
With it empty the page is the one from before. The script has no test
runner here, so its source is checked for the endpoints, the fixed
messages, and the calls it must not make; the page is driven by hand in a
browser. Made-up data only.
"""

import re
from pathlib import Path
from typing import Any

import pytest
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.admin import age_mfa_steps
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)

pytestmark = pytest.mark.django_db

SCRIPT = (
    Path(__file__).resolve().parent.parent / "static" / "accounts" / "admin_login.js"
)


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = ADMIN_ORIGIN


def _page(session: HeadlessSession) -> str:
    response = session.client.get(reverse("admin:login"))
    assert response.status_code == 200
    return str(response.content.decode())


def _offers_passkey(page: str) -> bool:
    return 'id="open-admin-passkey"' in page


def _offers_code(page: str) -> bool:
    row = re.search(r'<div class="form-row" id="open-admin-code-row"[^>]*>', page)
    assert row is not None
    return "hidden" not in row.group(0)


def test_the_login_page_offers_a_passkey_only_with_the_setting(settings: Any) -> None:
    session = HeadlessSession(BROWSER)
    page = _page(session)
    assert _offers_passkey(page)
    assert "Sign in with a passkey" in page
    assert not _offers_code(page)

    settings.ADMIN_WEBAUTHN_ORIGIN = ""
    page = _page(session)

    assert not _offers_passkey(page)
    assert "passkey" not in page.lower()


@pytest.mark.parametrize(
    ("passkey", "totp", "codes"),
    [
        (True, False, False),
        (True, False, True),
        (True, True, False),
        (False, True, False),
    ],
    ids=["passkey", "passkey-and-codes", "both", "totp"],
)
def test_the_code_page_offers_what_the_account_has(
    client: Client, passkey: bool, totp: bool, codes: bool
) -> None:
    staff = verified_account(mfa=False, is_staff=True)
    if passkey:
        stored_passkey(staff)
    if totp:
        enroll_totp(staff)
    if codes:
        RecoveryCodes.activate(staff)
    client.force_login(staff)
    session = client.session
    age_mfa_steps(session, 10**6)

    page = client.get(reverse("admin:login")).content.decode()

    assert 'data-mode="code"' in page
    assert _offers_passkey(page) is passkey
    assert _offers_code(page) is (totp or codes)
    assert staff.email not in page


def test_the_code_page_offers_only_codes_with_the_setting_empty(
    client: Client, settings: Any
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = ""
    staff = verified_account(mfa=False, is_staff=True)
    stored_passkey(staff)
    enroll_totp(staff)
    client.force_login(staff)
    age_mfa_steps(client.session, 10**6)

    page = client.get(reverse("admin:login")).content.decode()

    assert _offers_code(page)
    assert "passkey" not in page.lower()


@pytest.mark.parametrize("mode", ["login", "code"])
def test_the_page_runs_no_inline_script_and_keeps_the_policy(
    client: Client, settings: Any, mode: str
) -> None:
    if mode == "code":
        staff = verified_account(mfa=False, is_staff=True)
        stored_passkey(staff)
        enroll_totp(staff)
        client.force_login(staff)
        age_mfa_steps(client.session, 10**6)
    policies = []
    for origin in ("", ADMIN_ORIGIN):
        settings.ADMIN_WEBAUTHN_ORIGIN = origin
        response = client.get(reverse("admin:login"))
        content = response.content.decode()
        assert response.status_code == 200
        assert "<script>" not in content
        for tag in re.findall(r"<script[^>]*>", content):
            assert "src=" in tag
        assert not re.search(r"\son[a-z]+=", content)
        assert " style=" not in content
        policies.append(
            {
                name: value
                for name, value in response.headers.items()
                if name.lower().startswith("content-security-policy")
            }
        )

    assert policies[0]
    assert policies[0] == policies[1]


def test_the_script_uses_allauths_three_passkey_steps() -> None:
    source = SCRIPT.read_text()

    for endpoint in (
        "auth/webauthn/login",
        "auth/webauthn/authenticate",
        "auth/webauthn/reauthenticate",
    ):
        assert f'"{endpoint}"' in source


def test_the_script_encodes_the_credential_itself() -> None:
    """Older browsers have no JSON helpers, and some password managers
    return a credential whose own ``toJSON`` fails."""
    source = SCRIPT.read_text()

    assert "navigator.credentials.get(" in source
    assert ".toJSON(" not in source
    assert "parseRequestOptionsFromJSON" not in source


@pytest.mark.parametrize("key", ["passkey", "cancelled", "unsupported", "throttled"])
def test_the_script_has_a_fixed_message_for_each_passkey_failure(key: str) -> None:
    source = SCRIPT.read_text()
    messages = source[source.index("const MESSAGES") : source.index("};")]

    assert re.search(rf"^  {key}:", messages, re.MULTILINE)
    assert f'showError("{key}")' in source
    assert "${" not in messages


def test_the_cancelled_message_tells_of_the_pin() -> None:
    """The grant rule cannot see a security key with no PIN, so the page
    says what to do (ADR 0158)."""
    messages = SCRIPT.read_text().split("};")[0]
    cancelled = messages[messages.index("cancelled:") :]

    assert "PIN" in cancelled
    assert "code" in cancelled


def test_the_script_writes_text_never_markup() -> None:
    source = SCRIPT.read_text()

    assert "innerHTML" not in source
    assert "insertAdjacentHTML" not in source
    assert "error.message" not in source
