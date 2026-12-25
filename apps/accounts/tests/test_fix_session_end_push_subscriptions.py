"""Ending sessions for security deletes their push subscriptions (#369,
ADR 0075 item 7).

A subscription is kept only when its session times out. A password
change ends the other sessions and a reset ends every session: the
subscriptions those sessions registered go with them. The device that
changed its password keeps its own subscription, still linked to its
session after the key changes, so signing out there deletes it.
Made-up data and endpoints only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.usersessions.models import UserSession

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    RESET_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.notifications.models import PushSubscription
from apps.notifications.tests.test_sessions_and_sweep import _register

pytestmark = pytest.mark.django_db

EMAIL = "pushing.player@example.org"
ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-device"


@pytest.fixture
def account() -> Any:
    account = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    return account


def _signed_in(base: str) -> HeadlessSession:
    session = HeadlessSession(base)
    assert session.login(EMAIL).status_code == 200
    return session


def _endpoints() -> list[str]:
    return sorted(PushSubscription.objects.values_list("endpoint", flat=True))


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_reset_deletes_every_sessions_subscription(base: str, account: Any) -> None:
    _register(_signed_in(APP), f"{ENDPOINT}-a")
    _register(_signed_in(BROWSER), f"{ENDPOINT}-b")
    resetting = HeadlessSession(base)
    assert resetting.post("auth/password/request", {"email": EMAIL}).status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)

    resetting.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})

    assert _endpoints() == []


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_change_deletes_the_other_sessions_subscriptions_only(
    base: str, account: Any
) -> None:
    current, other = _signed_in(base), _signed_in(APP)
    _register(current, f"{ENDPOINT}-current")
    _register(other, f"{ENDPOINT}-other")

    response = current.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert response.status_code == 200
    assert _endpoints() == [f"{ENDPOINT}-current"]
    [row] = PushSubscription.objects.all()
    [live] = UserSession.objects.filter(user=account)
    assert row.session_id == live.pk


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_signing_out_after_a_change_deletes_the_devices_subscription(
    base: str, account: Any
) -> None:
    current = _signed_in(base)
    _register(current, f"{ENDPOINT}-current")
    current.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    current.logout()

    assert _endpoints() == []
