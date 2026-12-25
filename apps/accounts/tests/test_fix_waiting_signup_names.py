"""A provider signup that waits for its address to be verified holds no
second copy of the player's names (#177, ADR 0151).

allauth sets the signup form's names on the Account as plain attributes,
and kept them in the session with the login that waits. OPEN holds the
signup details there on purpose, and drops them once the Player exists;
nothing dropped this copy. Made-up data only.
"""

import json

import pytest
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY

from apps.accounts.tests.headless import (
    BROWSER,
    SIGNUP_DETAILS,
    SIGNUP_NAMES,
    HeadlessSession,
    verify_from_last_mail,
)
from apps.accounts.tests.social import provider_login
from apps.players.models import Player

pytestmark = pytest.mark.django_db

EMAIL = "chosen.address@example.org"


def test_a_waiting_provider_signup_holds_no_copy_of_the_names() -> None:
    session = HeadlessSession(BROWSER)
    provider_login(session, email="from.the.provider@example.org", verified=True)
    signup = session.post("auth/provider/signup", {"email": EMAIL, **SIGNUP_DETAILS})
    assert signup.status_code == 401, signup.content

    waiting = session.store()[LOGIN_SESSION_KEY]
    account = waiting["signal_kwargs"]["sociallogin"]["user"]
    assert account["email"] == EMAIL
    assert "first_name" not in account
    assert "last_name" not in account
    text = json.dumps(waiting)
    assert not any(name in text for name in SIGNUP_NAMES.values())

    # On another device, so only the stored details can make the Player.
    other_device = HeadlessSession(BROWSER)
    verify_from_last_mail(other_device.client, BROWSER, **other_device._headers())

    player = Player.objects.get(account__email=EMAIL)
    names = {"first_name": player.first_name, "last_name": player.last_name}
    assert names == SIGNUP_NAMES


def test_verifying_in_the_same_browser_finishes_the_signup() -> None:
    session = HeadlessSession(BROWSER)
    provider_login(session, email="from.the.provider@example.org", verified=True)
    session.post("auth/provider/signup", {"email": EMAIL, **SIGNUP_DETAILS})

    verify_from_last_mail(session.client, BROWSER, **session._headers())

    player = Player.objects.get(account__email=EMAIL)
    assert (player.first_name, player.last_name) == tuple(SIGNUP_NAMES.values())
