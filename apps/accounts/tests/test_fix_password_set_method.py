"""A password set, not changed, is recorded as a set (#100 review).

allauth's change endpoint sets a first password for an Account with no
usable one (no current password sent). Its ``password.change`` event
records ``{"method": "set"}``. Setting a first password needs a recent
reauthentication (#427). An Account with no usable password signed in
with a passkey (so it has MFA and reauthenticates with it, here with a
TOTP code) or through a provider (#176): without MFA, a provider signup
has no way to reauthenticate and sets a password by reset instead. Made-up data only.
"""

import pytest
from allauth.account.models import EmailAddress

from apps.accounts.tests.factories import UserFactory, totp_code, totp_secret
from apps.accounts.tests.headless import BROWSER, NEW_PASSWORD, HeadlessSession
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db


def test_setting_a_first_password_records_set() -> None:
    account = UserFactory.create(email="set.password@example.org", mfa=True)
    account.set_unusable_password()
    account.save()
    EmailAddress.objects.create(
        user=account, email=account.email, primary=True, verified=True
    )
    session = HeadlessSession(BROWSER)
    session.client.force_login(account)
    reauthenticated = session.post(
        "auth/2fa/reauthenticate", {"code": totp_code(totp_secret(account))}
    )
    assert reauthenticated.status_code == 200, reauthenticated.content

    response = session.post("account/password/change", {"new_password": NEW_PASSWORD})

    assert response.status_code == 200, response.content
    event = AuditEvent.objects.get(action=AuditAction.PASSWORD_CHANGE)
    assert event.after == {"method": "set"}
