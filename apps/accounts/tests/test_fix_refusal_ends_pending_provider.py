"""An age refusal ends the session's pending provider signup (#844).

A player who comes back from Google or Facebook has a pending signup in
the session: the provider, their id there, and their address. An age
refusal, whichever request gives it, removes all three and keeps the
refusal flag. Made-up data only.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from apps.accounts.tests.facebook import (
    FACEBOOK_ID,
    facebook_login,
    turn_facebook_on,
)
from apps.accounts.tests.google import GOOGLE_SUB, google_login, turn_google_on
from apps.accounts.tests.headless import BROWSER, SIGNUP_DETAILS, HeadlessSession
from apps.accounts.tests.social import pending_flow
from apps.players.models import Player
from apps.players.signup import SIGNUP_REFUSED_SESSION_KEY, is_signup_refused
from apps.players.tests.test_me_player_api import call
from apps.players.tests.test_me_player_refusal import (
    ADULT_BODY,
    REFUSED_ERRORS,
    SIGNUP_REFUSAL,
    log_in,
    verified_account,
    young_birth,
    young_body,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

EMAIL = "pending.player@example.org"


@dataclass(frozen=True)
class ProviderCase:
    """One provider: its id, the person's id there, and a whole login."""

    name: str
    uid: str
    log_in: Callable[[HeadlessSession], Any]

    def left_in(self, session: HeadlessSession) -> list[str]:
        """What the stored session holds of the provider's answer: any of
        its id, the person's id there, and their address."""
        text = json.dumps(dict(session.store().items()))
        return [value for value in (self.name, self.uid, EMAIL) if value in text]

    def start_signup(self, session: HeadlessSession) -> None:
        """Come back from the provider, with the signup left pending."""
        assert self.log_in(session).status_code == 302
        # Without all three here, finding none later would prove nothing.
        assert self.left_in(session) == [self.name, self.uid, EMAIL]


@pytest.fixture(params=["google", "facebook"])
def provider(
    request: pytest.FixtureRequest, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> ProviderCase:
    if request.param == "google":
        google = turn_google_on(settings, monkeypatch)
        return ProviderCase(
            "google",
            GOOGLE_SUB,
            lambda session: google_login(
                session, google, email=EMAIL, email_verified=True
            ),
        )
    facebook = turn_facebook_on(settings, monkeypatch)
    return ProviderCase(
        "facebook",
        FACEBOOK_ID,
        lambda session: facebook_login(session, facebook, email=EMAIL),
    )


@pytest.fixture
def session() -> HeadlessSession:
    return HeadlessSession(BROWSER)


def _provider_signup(session: HeadlessSession) -> Any:
    return session.post("auth/provider/signup", {"email": EMAIL, **SIGNUP_DETAILS})


def _assert_refused(response: Any) -> None:
    assert response.status_code == 400, response.json()
    assert response.json() == {"status": 400, "errors": SIGNUP_REFUSAL}


# The first refusal


def test_an_under_13_age_check_ends_the_pending_signup(
    provider: ProviderCase, session: HeadlessSession
) -> None:
    provider.start_signup(session)

    refused = session.age_check(**young_birth())

    _assert_refused(refused)
    assert provider.left_in(session) == []
    assert {k: v for k, v in session.store().items() if v} == {
        SIGNUP_REFUSED_SESSION_KEY: True
    }


def test_after_the_refusal_there_is_no_provider_signup_to_finish(
    provider: ProviderCase, session: HeadlessSession
) -> None:
    provider.start_signup(session)

    session.age_check(**young_birth())

    assert pending_flow(session) is None
    assert session.get("auth/provider/signup").status_code == 409
    assert _provider_signup(session).status_code == 409
    # The flag outlives the pending signup: an adult age changes nothing.
    _assert_refused(session.age_check())
    _assert_refused(session.signup())


def test_an_under_13_email_signup_ends_the_pending_signup(
    provider: ProviderCase, session: HeadlessSession
) -> None:
    provider.start_signup(session)

    refused = session.signup(**young_birth())

    _assert_refused(refused)
    assert provider.left_in(session) == []
    assert is_signup_refused(session.store())


def test_an_under_13_player_create_ends_the_pending_signup(
    provider: ProviderCase, session: HeadlessSession
) -> None:
    # The player started with the provider, then signed in with a password.
    provider.start_signup(session)
    verified_account()
    log_in(session)
    assert provider.uid in provider.left_in(session)

    refused = call(session, "POST", young_body())

    assert refused.status_code == 422
    assert refused.json()["errors"] == REFUSED_ERRORS
    assert provider.left_in(session) == []
    assert is_signup_refused(session.store())
    retry = call(session, "POST", ADULT_BODY)
    assert retry.content == refused.content
    assert not Player.objects.exists()


# A later refusal: a refused session that comes back from the provider


@pytest.mark.parametrize(
    "ask",
    [
        pytest.param(lambda session: session.age_check(), id="age check"),
        pytest.param(lambda session: session.password_check(), id="password check"),
        pytest.param(lambda session: session.signup(), id="email signup"),
        pytest.param(_provider_signup, id="provider signup"),
    ],
)
def test_a_later_refusal_ends_a_new_pending_signup(
    provider: ProviderCase,
    session: HeadlessSession,
    ask: Callable[[HeadlessSession], Any],
) -> None:
    session.age_check(**young_birth())
    provider.start_signup(session)

    refused = ask(session)

    _assert_refused(refused)
    assert provider.left_in(session) == []
    assert is_signup_refused(session.store())


# What does not end it


def test_an_adult_age_check_keeps_the_pending_signup(
    provider: ProviderCase, session: HeadlessSession
) -> None:
    provider.start_signup(session)

    assert session.age_check().status_code == 200

    assert provider.left_in(session) == [provider.name, provider.uid, EMAIL]
    signed_up = _provider_signup(session)
    assert signed_up.status_code in (200, 401), signed_up.json()
    # Google verified the address; Facebook's is verified by email first.
    pending = pending_flow(session)
    if provider.name == "google":
        assert signed_up.json()["meta"]["is_authenticated"] is True
        assert Player.objects.count() == 1
    else:
        assert pending is not None
        assert pending["id"] == "verify_email"


@pytest.mark.parametrize("birth_month", [..., "June", 13])
def test_a_missing_or_malformed_birth_month_keeps_the_pending_signup(
    provider: ProviderCase, session: HeadlessSession, birth_month: object
) -> None:
    provider.start_signup(session)

    answer = session.age_check(birth_month=birth_month)

    assert answer.status_code == 400
    assert [error["param"] for error in answer.json()["errors"]] == ["birth_month"]
    assert provider.left_in(session) == [provider.name, provider.uid, EMAIL]
    assert not is_signup_refused(session.store())
