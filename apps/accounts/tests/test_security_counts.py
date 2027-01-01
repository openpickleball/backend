"""Refused sign-ins, codes, and limits are counted (#816, ADR 0165), and the
answers do not change. Made-up data only."""

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account import app_settings as account_settings
from allauth.mfa import app_settings as mfa_settings
from django.conf import settings as django_settings
from django.core.cache import cache
from django.core.handlers.wsgi import WSGIHandler
from django.core.signals import request_finished, request_started
from django.db import close_old_connections
from django.test import RequestFactory

from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.google import CALLBACK_PATH, CODE, turn_google_on
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.passkey_flows import (
    AUTHENTICATE_PATH,
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    ready_for,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)
from config import counters, security_counts
from config.security_counts import REASONS, Kind
from config.tests.counter_store import CounterStore

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

EMAIL = "counted.player@example.org"
WRONG = "000000"
SIGN_IN = {"failed_sign_ins": 1}
SECOND_FACTOR = {"failed_second_factors": 1}


@pytest.fixture(params=[APP, BROWSER])
def base(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(autouse=True)
def _set_up(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    use_passkey_settings(settings)
    settings.MFA_TOTP_TOLERANCE = 1
    monkeypatch.setattr(security_counts, "_time", lambda: 1_773_054_000.0)


@pytest.fixture
def account() -> "_User":
    return verified_account(email=EMAIL)


# Failed sign-ins and codes


def test_a_wrong_password_is_a_failed_sign_in(
    base: str, account: "_User", counter_store: CounterStore
) -> None:
    response = HeadlessSession(base).login(EMAIL, "not-the-Passw0rd")

    assert response.status_code == 400
    assert counter_store.refusals() == SIGN_IN


def test_every_address_leaves_the_same_commands(
    base: str, account: "_User", counter_store: CounterStore
) -> None:
    """A known address, an unknown one, and one in another form (criterion 8)."""
    written = []
    for email in (EMAIL, "nobody.at.all@example.org", EMAIL.upper()):
        counter_store.written.clear()
        response = HeadlessSession(base).login(email, "not-the-Passw0rd")
        assert response.status_code == 400
        written.append(list(counter_store.written))

    assert written[0]
    assert written[0] == written[1] == written[2]


def test_a_sign_in_that_works_counts_nothing(
    base: str, account: "_User", counter_store: CounterStore
) -> None:
    assert HeadlessSession(base).login(EMAIL).status_code == 200

    assert counter_store.refusals() == {}


@pytest.mark.parametrize("data", [{}, {"email": "no-address", "password": "x"}])
def test_malformed_input_is_no_failure(
    base: str, data: dict[str, str], counter_store: CounterStore
) -> None:
    assert HeadlessSession(base).post("auth/login", data).status_code == 400

    assert counter_store.refusals() == {}


def test_a_wrong_password_at_reauthentication_is_a_failed_sign_in(
    base: str, account: "_User", counter_store: CounterStore
) -> None:
    session = HeadlessSession(base)
    session.login(EMAIL)

    assert session.reauthenticate("not-the-Passw0rd").status_code == 400

    assert counter_store.refusals() == SIGN_IN


def test_a_wrong_code_is_a_failed_second_factor(
    base: str, account: "_User", counter_store: CounterStore
) -> None:
    secret = enroll_totp(account).secret
    session = HeadlessSession(base)

    assert session.mfa_login(EMAIL, WRONG).status_code == 400
    assert counter_store.refusals() == SECOND_FACTOR
    assert (
        session.post("auth/2fa/authenticate", {"code": totp_code(secret)}).status_code
        == 200
    )
    assert session.mfa_reauthenticate(WRONG).status_code == 400

    assert counter_store.refusals() == {"failed_second_factors": 2}


@pytest.mark.parametrize(
    ("path", "counted"),
    [
        # The passkey is the whole sign-in there.
        (LOGIN_PATH, SIGN_IN),
        (AUTHENTICATE_PATH, SECOND_FACTOR),
        (REAUTHENTICATE_PATH, SECOND_FACTOR),
    ],
)
def test_a_refused_passkey_counts_by_its_step(
    base: str,
    account: "_User",
    path: str,
    counted: dict[str, int],
    counter_store: CounterStore,
) -> None:
    passkey = stored_passkey(account)
    session = ready_for(base, account, passkey, path)
    assert counter_store.refusals() == {}

    response = send_passkey(session, path, passkey, origin="https://evil.example.org")

    assert response.status_code == 400
    assert counter_store.refusals() == counted


def test_a_wrong_code_while_adding_an_app_is_no_failure(
    base: str, account: "_User", counter_store: CounterStore, settings: Any
) -> None:
    session = HeadlessSession(base)
    session.login(EMAIL)
    session.reauthenticate()
    session.get("account/authenticators/totp")

    assert (
        session.post("account/authenticators/totp", {"code": WRONG}).status_code == 400
    )
    assert counter_store.refusals() == {}

    # Its lockout is allauth's failed sign-in limit, answered with a 400.
    settings.ACCOUNT_RATE_LIMITS = {"login_failed": "0/m/ip"}
    response = session.post("account/authenticators/totp", {"code": WRONG})
    assert response.status_code == 400
    assert counter_store.refusals() == {"rate_limited:login_failed": 1}


# Limits


def _signed_in(session: HeadlessSession) -> None:
    assert session.login(EMAIL).status_code == 200


def _callback(session: HeadlessSession) -> Any:
    return session.client.get(CALLBACK_PATH, {"state": "made-up", "code": CODE})


def _add_totp(session: HeadlessSession) -> Any:
    assert session.reauthenticate().status_code == 200
    path = "account/authenticators/totp"
    secret = session.get(path).json()["meta"]["secret"]
    return session.post(path, {"code": totp_code(secret)})


type _Send = Callable[[HeadlessSession], Any]
_NEW = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
# One request for each path behind each limit. The limits by user need a
# session first.
SIGNED_IN = {
    "reauthenticate",
    "change_password",
    "password_changed",
    "manage_email",
    "add_sign_in_method",
    "change_sign_in_method",
}
# A limit counted under the name of another one on the same path.
COUNTED_AS = {
    "add_sign_in_method": "change_sign_in_method",
    "password_changed": "change_password",
}
LIMITED: list[tuple[str, _Send]] = [
    ("login", lambda s: s.login(EMAIL)),
    ("login_failed", lambda s: s.login(EMAIL)),
    ("signup", lambda s: s.signup()),
    ("signup", lambda s: s.age_check()),
    ("signup", lambda s: s.password_check()),
    ("reset_password", lambda s: s.post("auth/password/request", {"email": EMAIL})),
    (
        "reset_password_from_key",
        lambda s: s.post("auth/password/reset", {"key": "x", "password": "x"}),
    ),
    ("reauthenticate", lambda s: s.reauthenticate()),
    ("change_password", lambda s: s.post("account/password/change", _NEW)),
    ("password_changed", lambda s: s.post("account/password/change", _NEW)),
    ("manage_email", lambda s: s.post("account/email", {"email": "n@example.org"})),
    # Its other paths: test_fix_sign_in_change_limit.py.
    ("add_sign_in_method", _add_totp),
    ("change_sign_in_method", _add_totp),
    ("webauthn_login", lambda s: s.post("auth/webauthn/login", {"credential": {}})),
]
BROWSER_LIMITED: list[tuple[str, _Send]] = [
    ("signup", lambda s: s.post("auth/provider/signup", {"email": EMAIL})),
    ("provider_callback", _callback),
]
# OPEN verifies addresses by link, so allauth skips the second email and
# refuses nothing.
NEVER_REFUSED = {"confirm_email"}


def _use_up(settings: Any, name: str) -> None:
    setting = "MFA_RATE_LIMITS" if name == "webauthn_login" else "ACCOUNT_RATE_LIMITS"
    setattr(settings, setting, {name: "0/m/ip"})


def _check_limit(
    base: str, name: str, send: _Send, settings: Any, store: CounterStore
) -> None:
    session = HeadlessSession(base)
    if name in SIGNED_IN:
        _signed_in(session)
    _use_up(settings, name)

    response = send(session)

    assert response.status_code == (302 if name == "provider_callback" else 429)
    assert store.refusals() == {f"rate_limited:{COUNTED_AS.get(name, name)}": 1}


@pytest.mark.parametrize(("name", "send"), LIMITED)
def test_each_limit_counts_by_its_name(
    base: str,
    name: str,
    send: _Send,
    account: "_User",
    settings: Any,
    counter_store: CounterStore,
) -> None:
    _check_limit(base, name, send, settings, counter_store)


@pytest.mark.parametrize(("name", "send"), BROWSER_LIMITED)
def test_each_provider_limit_counts_by_its_name(
    name: str,
    send: _Send,
    account: "_User",
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    counter_store: CounterStore,
) -> None:
    turn_google_on(settings, monkeypatch)
    _check_limit(BROWSER, name, send, settings, counter_store)


def test_each_limit_in_the_settings_has_a_test_and_a_label() -> None:
    names = {*django_settings.ACCOUNT_RATE_LIMITS, *django_settings.MFA_RATE_LIMITS}
    tested = {name for name, _ in [*LIMITED, *BROWSER_LIMITED]}

    assert names == tested | NEVER_REFUSED
    assert names - set(COUNTED_AS) <= set(REASONS[Kind.RATE_LIMITED])
    # allauth's own limits for what OPEN has turned off.
    assert {*account_settings.RATE_LIMITS, *mfa_settings.RATE_LIMITS} - names == {
        "change_phone",
        "request_login_code",
        "verify_phone",
    }


# The answer


@pytest.fixture
def _keep_the_connection() -> Iterator[None]:
    """As the test client does: closing it would end the test's transaction."""
    for signal in (request_started, request_finished):
        signal.disconnect(close_old_connections)
    yield
    for signal in (request_started, request_finished):
        signal.connect(close_old_connections)


def _raw_login() -> Any:
    """The answer as gunicorn gets it, before gunicorn closes it."""
    request = RequestFactory().post(
        f"{APP}/auth/login",
        {"email": EMAIL, "password": "not-the-Passw0rd"},
        content_type="application/json",
    )
    handler: Any = WSGIHandler()
    return handler(request.environ, lambda *args: None)


@pytest.mark.usefixtures("_keep_the_connection")
def test_the_write_comes_after_the_answer(
    account: "_User", counter_store: CounterStore
) -> None:
    response = _raw_login()
    body = b"".join(response)

    assert response.status_code == 400
    assert body
    assert counter_store.calls == 0

    response.close()

    assert counter_store.refusals() == SIGN_IN


@pytest.mark.usefixtures("_keep_the_connection")
def test_a_write_that_fails_changes_no_answer(
    account: "_User", monkeypatch: pytest.MonkeyPatch
) -> None:
    def answer() -> tuple[int, dict[str, str], bytes]:
        response = _raw_login()
        body = b"".join(response)
        response.close()
        headers = {
            name: value
            for name, value in response.items()
            if name not in ("X-Request-ID", "Date")
        }
        return response.status_code, headers, body

    def broken(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("made-up host")

    before = answer()
    assert before[0] == 400
    monkeypatch.setattr(counters, "write", broken)

    assert answer() == before


def test_a_refused_sign_in_adds_no_cache_key(account: "_User") -> None:
    """The limits and their keys stay as they were (criterion 7)."""
    cache.clear()
    HeadlessSession(APP).login(EMAIL, "not-the-Passw0rd")

    keys = {key.split(":", 2)[2] for key in cache._cache}  # type: ignore[attr-defined]
    assert {tuple(key.split(":")[:5]) for key in keys} == {
        ("allauth", "rl", "allauth.account", "login", "30/60/ip"),
        ("allauth", "rl", "allauth.account", "login_failed", "10/60/ip"),
        ("allauth", "rl", "allauth.account", "login_failed", "5/300.0/key"),
        ("allauth", "rl", "allauth.account", "login_failed", "20/3600/key"),
    }
