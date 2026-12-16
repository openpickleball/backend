"""A TOTP period edge between making a code and using it (#642).

With the default ``MFA_TOTP_TOLERANCE`` of 0, a code made by
``totp_code()`` in one 30-second period and checked by allauth in the
next was refused, and a two-factor test failed now and then. The root
conftest holds the TOTP clock still for every test, so the edge can no
longer fall between the two steps. Made-up Accounts only.
"""

import time
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa import app_settings as mfa_settings
from allauth.mfa.totp.internal.auth import (
    format_hotp_value,
    hotp_value,
    yield_hotp_counters_from_time,
)

from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import APP, PASSWORD, HeadlessSession

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_clock_drift(settings: Any) -> None:
    """allauth's default: only the current period's code is accepted."""
    settings.MFA_TOTP_TOLERANCE = 0


@pytest.fixture
def account() -> "_User":
    """A made-up Account with a verified login address."""
    account = UserFactory.create(password=PASSWORD)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    return account


def test_a_code_still_logs_in_after_the_period_ends(
    account: "_User", monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = enroll_totp(account).secret
    code = totp_code(secret)
    # The real clock moves on a whole period before the code is checked.
    later = time.time() + mfa_settings.TOTP_PERIOD
    monkeypatch.setattr(time, "time", lambda: later)

    response = HeadlessSession(APP).mfa_login(account.email, code)

    assert response.status_code == 200


def test_offsets_name_the_neighbouring_periods_of_the_held_clock() -> None:
    secret = "JBSWY3DPEHPK3PXP"
    counter = next(yield_hotp_counters_from_time())

    def code_at(count: int) -> str:
        return str(format_hotp_value(hotp_value(secret, count)))

    assert totp_code(secret) == code_at(counter)
    assert totp_code(secret, -1) == code_at(counter - 1)
    assert totp_code(secret, 1) == code_at(counter + 1)
    assert len({totp_code(secret, step) for step in (-1, 0, 1)}) == 3
