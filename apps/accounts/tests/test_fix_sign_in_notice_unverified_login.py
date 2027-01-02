"""A change is never mailed to a login address nobody verified (#976, ADR
0081).

Staff can change an Account's login address in the admin, and may mistype
it. The player's sessions stay signed in. When the player then changed how
they sign in, the email went to the mistyped address, which may be another
person's. Made-up data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.core import mail

from apps.accounts.tests.headless import APP, NEW_PASSWORD, PASSWORD
from apps.accounts.tests.passkey_flows import use_passkey_settings
from apps.accounts.tests.sign_in_changes import CHANGES, ready
from apps.emails.models import QueuedEmail

pytestmark = pytest.mark.django_db

MISTYPED = "mistyped.player@example.org"


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


# A reset's key goes to the address first, and allauth refuses to disconnect
# the last provider account without a verified address, so neither is here.
NOT_HERE = ("password_reset", "provider_disconnected")


@pytest.mark.parametrize(("name", "base"), [c for c in CHANGES if c[0] not in NOT_HERE])
def test_a_change_sends_nothing_to_an_unverified_login(name: str, base: str) -> None:
    change = ready(name, base)
    account = change.account
    account.refresh_from_db()
    # As the admin's change of the login saves it.
    account.email = MISTYPED
    account.save()
    assert not EmailAddress.objects.filter(user=account).exists()
    mail.outbox.clear()

    response = change.act()

    assert response.status_code in (200, 302), response.content
    assert mail.outbox == []
    assert not QueuedEmail.objects.filter(to=MISTYPED).exists()


def test_an_unverified_row_of_the_login_does_not_count() -> None:
    change = ready("password_changed", APP)
    EmailAddress.objects.filter(user=change.account).update(verified=False)
    mail.outbox.clear()

    assert change.act().status_code == 200

    change.account.refresh_from_db()
    assert change.account.check_password(NEW_PASSWORD)
    assert not change.account.check_password(PASSWORD)
    assert mail.outbox == []
