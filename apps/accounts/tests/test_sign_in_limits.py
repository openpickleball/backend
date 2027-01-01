"""Which changes to the sign-in methods share a limit (#976).

``add_sign_in_method`` counts what adds for the whole Account.
``change_sign_in_method`` counts every change in the session that makes it.
Made-up data only.
"""

from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from django.core.cache import cache

from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.sign_in_changes import (
    CODES_PATH,
    TOTP_PATH,
    remove_every_passkey,
)

pytestmark = pytest.mark.django_db

both_clients = pytest.mark.parametrize("base", [APP, BROWSER], ids=["app", "browser"])


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


def _limits(settings: Any, **rates: str) -> None:
    settings.ACCOUNT_RATE_LIMITS = {**settings.ACCOUNT_RATE_LIMITS, **rates}


def _sessions(base: str, passkey: Any, count: int) -> list[HeadlessSession]:
    """Sessions past a two-factor reauthentication with ``passkey``."""
    sessions = [HeadlessSession(base) for _ in range(count)]
    for session in sessions:
        for path in (LOGIN_PATH, REAUTHENTICATE_PATH):
            assert send_passkey(session, path, passkey).status_code == 200
    return sessions


@both_clients
def test_a_new_authenticator_app_counts_for_the_account(
    base: str, settings: Any
) -> None:
    account = verified_account()
    one, other = _sessions(base, stored_passkey(account), 2)
    secret: str = other.get(TOTP_PATH).json()["meta"]["secret"]
    _limits(settings, add_sign_in_method="1/h/user")
    assert one.post(CODES_PATH, {}).status_code == 200

    refused = other.post(TOTP_PATH, {"code": totp_code(secret)})

    assert refused.status_code == 429
    assert not Authenticator.objects.filter(user=account, type="totp").exists()


@both_clients
def test_removals_count_in_their_own_session(base: str, settings: Any) -> None:
    account = verified_account()
    enroll_totp(account)
    one, other = _sessions(base, stored_passkey(account), 2)
    _limits(settings, change_sign_in_method="1/h/key")
    assert one.post(CODES_PATH, {}).status_code == 200

    assert one.delete(TOTP_PATH).status_code == 429
    assert other.delete(TOTP_PATH).status_code == 200
    assert remove_every_passkey(other, account).status_code == 429


@both_clients
def test_the_cache_never_holds_the_session_key(
    base: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    [session] = _sessions(base, stored_passkey(verified_account()), 1)
    key = session.store().session_key
    assert key
    stored: list[str] = []
    set_value = cache.set

    def record(name: str, *args: Any, **kwargs: Any) -> Any:
        stored.append(name)
        return set_value(name, *args, **kwargs)

    monkeypatch.setattr(cache, "set", record)

    assert session.post(CODES_PATH, {}).status_code == 200

    assert any("change_sign_in_method" in name for name in stored)
    assert not any(key in name for name in stored)
