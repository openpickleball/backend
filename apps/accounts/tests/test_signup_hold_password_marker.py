"""Verification makes the Player only while the sign-up password stands
(#476, ADR 0094).

Anyone can sign up with an address they do not own. The stored row keeps
a marker of the Account's password at sign-up; a password reset or
change before the Player exists means the details may be a stranger's,
so verification makes nothing. The owner then sees the stored details
(``GET /api/v1/me/signup-details``) and confirms them with an empty
create, or replaces them with a body. Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.cache import cache

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    RESET_PREFIX,
    SESSION_EMAIL,
    SIGNUP_FULL_NAME,
    SIGNUP_GENDER_DIVISION,
    SIGNUP_LOCATION,
    SIGNUP_NAMES,
    VERIFY_PREFIX,
    HeadlessSession,
    csrf_header,
    key_from_link,
    link_in_last_mail,
)
from apps.players.models import Player, SignupHold
from apps.players.signup import SignupDetails, store_signup_hold

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

ME_PLAYER = "/api/v1/me/player"
SIGNUP_DETAILS = "/api/v1/me/signup-details"
OWN_BODY = {
    "first_name": "Owner",
    "last_name": "Truename",
    "birth_year": 1979,
    "birth_month": 12,
    "gender_division": "mens",
    "city": "Hillcrest",
    "region": "Maine",
}


@pytest.fixture(autouse=True)
def _clear_rate_limits() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _headers(session: HeadlessSession) -> dict[str, str]:
    if session.base == BROWSER:
        return csrf_header(session.client)
    return {"X-Session-Token": session.token or ""}


def _get(session: HeadlessSession, path: str) -> Any:
    return session.client.get(path, headers=_headers(session))


def _create(session: HeadlessSession, data: dict[str, Any]) -> Any:
    return session.client.post(
        ME_PLAYER,
        json.dumps(data),
        content_type="application/json",
        headers=_headers(session),
    )


def _verify_key() -> str:
    return key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)


def _reset_password(base: str) -> None:
    resetting = HeadlessSession(base)
    response = resetting.post("auth/password/request", {"email": SESSION_EMAIL})
    assert response.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    resetting.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})


def _signup_reset_verify_login(base: str, **fields: object) -> HeadlessSession:
    assert HeadlessSession(base).signup(**fields).status_code == 401
    verify_key = _verify_key()
    _reset_password(base)
    HeadlessSession(base).post("auth/email/verify", {"key": verify_key})
    session = HeadlessSession(base)
    assert session.login(SESSION_EMAIL, NEW_PASSWORD).status_code == 200
    return session


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_an_unchanged_password_still_makes_the_player(base: str) -> None:
    assert HeadlessSession(base).signup().status_code == 401

    HeadlessSession(base).post("auth/email/verify", {"key": _verify_key()})

    assert Player.objects.count() == 1
    assert not SignupHold.objects.exists()


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_reset_before_verifying_makes_no_player(base: str) -> None:
    session = _signup_reset_verify_login(base)

    assert not Player.objects.exists()
    assert SignupHold.objects.count() == 1
    response = _get(session, SIGNUP_DETAILS)
    assert response.status_code == 200, response.content
    assert response.json() == {
        **SIGNUP_NAMES,
        "birth_year": 1990,
        "birth_month": 6,
        "gender_division": SIGNUP_GENDER_DIVISION,
        **SIGNUP_LOCATION,
        "estimated_rating": None,
    }


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_an_empty_create_confirms_the_stored_details(base: str) -> None:
    session = _signup_reset_verify_login(base)

    response = _create(session, {})

    assert response.status_code == 201, response.json()
    assert response.json()["display_name"] == SIGNUP_FULL_NAME
    assert not SignupHold.objects.exists()
    assert _get(session, SIGNUP_DETAILS).status_code == 404


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_create_with_a_body_replaces_the_stored_details(base: str) -> None:
    session = _signup_reset_verify_login(base)

    response = _create(session, OWN_BODY)

    assert response.status_code == 201, response.json()
    player = Player.objects.get()
    assert (player.first_name, player.last_name) == ("Owner", "Truename")
    assert (player.birth_year, player.birth_month) == (1979, 12)
    assert player.gender_division == "mens"
    assert (player.city, player.region) == ("Hillcrest", "Maine")
    assert not SignupHold.objects.exists()


def test_a_replacing_body_still_gets_the_age_checks() -> None:
    session = _signup_reset_verify_login(APP)

    response = _create(session, {**OWN_BODY, "birth_year": 2024, "birth_month": 1})

    assert response.status_code == 422
    assert not Player.objects.exists()


def test_a_squatter_cannot_set_the_owners_details() -> None:
    # A stranger signs up with the owner's address and their own details.
    stranger = HeadlessSession(APP)
    assert (
        stranger.signup(first_name="Stranger", last_name="Squatley").status_code == 401
    )
    verify_key = _verify_key()
    # The owner signs up too (taken: no row), resets, verifies, logs in.
    assert HeadlessSession(APP).signup().status_code == 401
    assert SignupHold.objects.count() == 1
    _reset_password(APP)
    HeadlessSession(APP).post("auth/email/verify", {"key": verify_key})
    owner = HeadlessSession(APP)
    assert owner.login(SESSION_EMAIL, NEW_PASSWORD).status_code == 200

    assert not Player.objects.exists()
    response = _create(owner, OWN_BODY)

    assert response.status_code == 201, response.json()
    player = Player.objects.get()
    assert (player.first_name, player.last_name) == ("Owner", "Truename")
    assert not SignupHold.objects.exists()


def _not_found_body(client_account: Any) -> Any:
    session = HeadlessSession(APP)
    session.client.force_login(client_account)
    response = session.client.get(SIGNUP_DETAILS)
    assert response.status_code == 404
    return response.json()


def test_not_verified_and_no_row_get_the_same_404() -> None:
    details = SignupDetails(1984, 4, "mens", "Made", "Upnorth", "", "")
    unverified = UserFactory.create()
    store_signup_hold(unverified, details)
    without_row = UserFactory.create()
    EmailAddress.objects.create(
        user=without_row, email=without_row.email, primary=True, verified=True
    )

    assert _not_found_body(unverified) == _not_found_body(without_row)
    assert get_user_model().objects.count() == 2
