"""The passkey step of ``ADMIN_REQUIRE_PASSKEY`` (#979) meets the sign-in
change emails and their limits (#976).

With the setting on, a staff member with a passkey needs a passkey step to add
or remove one. A request refused for want of it sends no email and counts
against no limit. One that is let through sends one email, and the hourly
limits still hold. Made-up data only.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
from django.core import mail

from apps.accounts.passkeys import remove_lost_method
from apps.accounts.tests.admin import verified_account
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    creation_options,
    new_passkey,
    passkeys,
    post_registration,
    reauthenticate_with,
    stored_passkey,
    use_passkey_settings,
)
from apps.accounts.tests.sign_in_changes import remove_every_passkey

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.accounts.tests.webauthn import SoftwarePasskey

pytestmark = pytest.mark.django_db

SUBJECT = "Your OPEN sign-in details changed"

both_clients = pytest.mark.parametrize("base", [APP, BROWSER], ids=["app", "browser"])


@pytest.fixture(autouse=True)
def _settings(settings: Any) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = ADMIN_ORIGIN
    settings.ADMIN_REQUIRE_PASSKEY = True


@dataclass
class Staff:
    """A staff member with TOTP and a passkey, just past a code."""

    account: "_User"
    passkey: "SoftwarePasskey"
    session: HeadlessSession


def _staff(base: str) -> Staff:
    account = verified_account(is_staff=True)
    secret = enroll_totp(account).secret
    passkey = stored_passkey(account)
    session = HeadlessSession(base)
    assert session.mfa_login(account.email, totp_code(secret)).status_code == 200
    assert session.mfa_reauthenticate(totp_code(secret, 1)).status_code == 200
    mail.outbox.clear()
    return Staff(account, passkey, session)


def _limit(settings: Any, **rates: str) -> None:
    settings.ACCOUNT_RATE_LIMITS = {**settings.ACCOUNT_RATE_LIMITS, **rates}


def _subjects() -> list[str]:
    return [str(message.subject) for message in mail.outbox]


@both_clients
def test_a_request_refused_for_a_passkey_sends_and_counts_nothing(
    base: str, settings: Any
) -> None:
    staff = _staff(base)
    _limit(settings, add_sign_in_method="1/h/user", change_sign_in_method="1/h/key")

    for _ in range(2):
        assert post_registration(staff.session, {}).status_code == 401
        assert remove_every_passkey(staff.session, staff.account).status_code == 401

    assert mail.outbox == []
    # The one change each limit allows is still there.
    reauthenticate_with(staff.session, staff.passkey)
    credential = new_passkey().register(creation_options(staff.session))
    assert post_registration(staff.session, credential).status_code == 200
    assert _subjects() == [SUBJECT]


@both_clients
def test_each_passkey_change_sends_one_email(base: str) -> None:
    staff = _staff(base)
    reauthenticate_with(staff.session, staff.passkey)
    credential = new_passkey().register(creation_options(staff.session))

    assert post_registration(staff.session, credential).status_code == 200
    assert _subjects() == [SUBJECT]

    mail.outbox.clear()
    assert len(passkeys(staff.account)) == 2
    assert remove_every_passkey(staff.session, staff.account).status_code == 200
    assert _subjects() == [SUBJECT]


@both_clients
def test_the_limits_hold_after_the_passkey_step(base: str, settings: Any) -> None:
    staff = _staff(base)
    reauthenticate_with(staff.session, staff.passkey)
    credential = new_passkey().register(creation_options(staff.session))
    before = [row.pk for row in passkeys(staff.account)]

    _limit(settings, add_sign_in_method="0/h/user")
    assert post_registration(staff.session, credential).status_code == 429
    _limit(settings, change_sign_in_method="0/h/key")
    assert remove_every_passkey(staff.session, staff.account).status_code == 429

    assert [row.pk for row in passkeys(staff.account)] == before
    assert mail.outbox == []


def test_an_only_passkey_removed_at_the_console_sends_one_email(
    django_capture_on_commit_callbacks: Any,
) -> None:
    account = verified_account(is_staff=True)
    stored_passkey(account)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        remove_lost_method(account.pk, "webauthn", "Made-up lost phone")

    assert _subjects() == [SUBJECT]
    assert "OPEN staff" in mail.outbox[0].body
