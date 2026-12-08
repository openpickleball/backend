"""A signup hold in the old shape is removed once the Player exists
(issue #389, ADR 0070).

A hold written before the legal name was derived holds a ``legal_name``
and a ``first_name``, no ``last_name``. It is refused like a malformed
hold, so the Player create endpoint takes every value from the body. It
still holds plain-text names, the age, and the division for this
Account, so a create that makes the Player, and a 409, remove it. Made-up
data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache

from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    PASSWORD,
    SESSION_EMAIL,
    VERIFY_PREFIX,
    HeadlessSession,
    csrf_header,
    key_from_link,
    link_in_last_mail,
)
from apps.players.models import Player
from apps.players.signup import SIGNUP_DETAILS_SESSION_KEY
from apps.players.tests.factories import PlayerFactory

pytestmark = [
    pytest.mark.django_db,
    # Sign-up as before #476: these tests drive the session hold.
    pytest.mark.usefixtures("commit_after_each_request", "session_hold_only"),
]

ME_PLAYER = "/api/v1/me/player"
BODY = {
    "first_name": "Sam",
    "last_name": "Quillfeather",
    "birth_year": 1988,
    "birth_month": 2,
    "gender_division": "mens",
}


@pytest.fixture(autouse=True)
def _clear_rate_limits() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _own_account() -> Any:
    return get_user_model()._default_manager.get_by_natural_key(SESSION_EMAIL)


def _old_shape_session(base: str) -> HeadlessSession:
    """A signed-in session whose hold for its Account has the old shape."""
    session = HeadlessSession(base)
    assert session.signup().status_code == 401
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)
    session.post("auth/email/verify", {"key": key})
    login = session.post("auth/login", {"email": SESSION_EMAIL, "password": PASSWORD})
    assert login.status_code == 200
    store = session.store()
    held = dict(store[SIGNUP_DETAILS_SESSION_KEY])
    held["legal_name"] = f"{held['first_name']} {held.pop('last_name')}"
    store[SIGNUP_DETAILS_SESSION_KEY] = held
    store.save()
    return session


def _create(session: HeadlessSession, body: dict[str, Any]) -> Any:
    if session.base == BROWSER:
        headers = csrf_header(session.client)
    else:
        headers = {"X-Session-Token": session.token or ""}
    return session.client.post(
        ME_PLAYER, body, content_type="application/json", headers=headers
    )


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_an_old_shape_hold_asks_for_the_names(base: str) -> None:
    session = _old_shape_session(base)

    response = _create(session, {})

    assert response.status_code == 422
    errors = {(e["field"], e["code"]) for e in response.json()["errors"]}
    assert {("body.first_name", "missing"), ("body.last_name", "missing")} <= errors
    assert not Player.objects.exists()


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_create_from_the_body_removes_an_old_shape_hold(base: str) -> None:
    session = _old_shape_session(base)

    response = _create(session, BODY)

    assert response.status_code == 201
    body = response.json()
    assert (body["first_name"], body["last_name"]) == ("Sam", "Quillfeather")
    assert SIGNUP_DETAILS_SESSION_KEY not in session.store()


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_create_for_an_existing_player_removes_an_old_shape_hold(base: str) -> None:
    session = _old_shape_session(base)
    PlayerFactory.create(account=_own_account())

    response = _create(session, BODY)

    assert response.status_code == 200
    assert SIGNUP_DETAILS_SESSION_KEY not in session.store()
