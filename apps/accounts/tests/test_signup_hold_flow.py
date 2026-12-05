"""Sign-up details are kept until the Player exists (issue #476, ADR 0093).

Sign-up stores its details in a ``players.SignupHold`` row for the new
Account. Verifying the login address creates the Player from that row, in
any browser or device, so a player never enters the details twice. Made-up
data only.
"""

from collections.abc import Iterator

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache

from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    SESSION_EMAIL,
    SIGNUP_GENDER_DIVISION,
    SIGNUP_LOCATION,
    SIGNUP_NAMES,
    HeadlessSession,
)
from apps.players.models import SignupHold
from apps.players.signup import SIGNUP_DETAILS_SESSION_KEY, stored_signup_details

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]


@pytest.fixture(autouse=True)
def _clear_rate_limits() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _session(session: HeadlessSession) -> SessionBase:
    """The Django session behind a headless client's cookie or token."""
    if session.base == APP:
        assert session.token
        return SessionStore(session_key=session.token)
    return session.client.session


def _account() -> object:
    return get_user_model().objects.get_by_natural_key(SESSION_EMAIL)


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_signup_stores_one_row_with_the_signup_details(base: str) -> None:
    HeadlessSession(base).signup()

    account = _account()
    assert SignupHold.objects.count() == 1
    details = stored_signup_details(account)  # type: ignore[arg-type]
    assert details is not None
    assert (details.first_name, details.last_name) == (
        SIGNUP_NAMES["first_name"],
        SIGNUP_NAMES["last_name"],
    )
    assert (details.birth_year, details.birth_month) == (1990, 6)
    assert details.gender_division == SIGNUP_GENDER_DIVISION
    assert (details.city, details.region) == (
        SIGNUP_LOCATION["city"],
        SIGNUP_LOCATION["region"],
    )


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_taken_address_writes_no_row_and_leaves_the_existing_row(base: str) -> None:
    HeadlessSession(base).signup()
    hold = SignupHold.objects.get()
    before = (hold.pk, hold.created_at, stored_signup_details(hold.account))

    second = HeadlessSession(base)
    response = second.signup(first_name="Other", last_name="Madeupname")

    assert response.status_code == 401
    assert SignupHold.objects.count() == 1
    hold = SignupHold.objects.get()
    assert (hold.pk, hold.created_at, stored_signup_details(hold.account)) == before
    # The session is written as for a new address: held bound to none.
    held = _session(second)[SIGNUP_DETAILS_SESSION_KEY]
    assert held["account"] is None


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_an_under_13_signup_writes_no_row(base: str) -> None:
    response = HeadlessSession(base).signup(birth_year=2024, birth_month=1)

    assert response.status_code == 400
    assert not get_user_model().objects.exists()
    assert not SignupHold.objects.exists()


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_future_age_signup_writes_no_row(base: str) -> None:
    response = HeadlessSession(base).signup(birth_year=2999, birth_month=1)

    assert response.status_code == 400
    assert not SignupHold.objects.exists()
