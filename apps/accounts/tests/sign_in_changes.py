"""Each change to how an Account signs in, ready to make (#976).

``ready(name, base)`` prepares an Account and a session up to the one
request that makes the change, and returns that request as ``act``. A
test clears what the preparation left behind, calls ``act``, and checks
what the change did. Each module that uses these calls
``use_passkey_settings`` first. Made-up data only.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from allauth.socialaccount.models import SocialAccount

from apps.accounts.passkeys import public_passkey_id
from apps.accounts.tests.factories import enroll_totp, totp_code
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
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    PASSKEY_PATH,
    REAUTHENTICATE_PATH,
    creation_options,
    new_passkey,
    passkeys,
    post_registration,
    send_passkey,
    signed_in,
    stored_passkey,
    verified_account,
)
from apps.accounts.tests.social import provider_answers, redirect_to_provider

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

TOTP_PATH = "account/authenticators/totp"
CODES_PATH = "account/authenticators/recovery-codes"
PROVIDERS_PATH = "account/providers"
UID = "515100000000000042"
PASSKEY_NAME = "Phone"


@dataclass
class Ready:
    """An Account one request away from a change."""

    account: "_User"
    session: HeadlessSession
    act: Callable[[], Any]
    # Values the change handles that no email may hold.
    secrets: list[str]


def past_mfa(base: str, account: "_User") -> tuple[HeadlessSession, list[str]]:
    """A session of ``account``, given TOTP, just past a two-factor
    reauthentication, and the secret and codes."""
    enrollment = enroll_totp(account)
    session = HeadlessSession(base)
    codes = enrollment.recovery_codes
    assert session.mfa_login(account.email, codes[0]).status_code == 200
    code = totp_code(enrollment.secret)
    assert session.mfa_reauthenticate(code).status_code == 200
    return session, [enrollment.secret, *codes]


def past_passkey(base: str, account: "_User", *, count: int = 1) -> HeadlessSession:
    """A session signed in and reauthenticated with one of ``count``
    passkeys of ``account``."""
    passkey = [stored_passkey(account) for _ in range(count)][-1]
    session = HeadlessSession(base)
    assert send_passkey(session, LOGIN_PATH, passkey).status_code == 200
    assert send_passkey(session, REAUTHENTICATE_PATH, passkey).status_code == 200
    return session


def reset_key(session: HeadlessSession, account: "_User") -> str:
    """The key of a reset email asked for from ``session``."""
    asked = session.post("auth/password/request", {"email": account.email})
    assert asked.status_code == 200, asked.content
    return key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)


def _password_changed(base: str) -> Ready:
    account = verified_account()
    session = signed_in(base, account)
    sent = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    return Ready(
        account,
        session,
        lambda: session.post("account/password/change", sent),
        [PASSWORD, NEW_PASSWORD],
    )


def _password_set(base: str) -> Ready:
    account = verified_account()
    account.set_unusable_password()
    account.save()
    session = past_passkey(base, account)
    sent = {"new_password": NEW_PASSWORD}
    return Ready(
        account,
        session,
        lambda: session.post("account/password/change", sent),
        [NEW_PASSWORD],
    )


def _password_reset(base: str) -> Ready:
    account = verified_account()
    session = HeadlessSession(base)
    key = reset_key(session, account)
    sent = {"key": key, "password": NEW_PASSWORD}
    return Ready(
        account,
        session,
        lambda: session.post("auth/password/reset", sent),
        [key, NEW_PASSWORD],
    )


def _totp_added(base: str) -> Ready:
    account = verified_account()
    session = signed_in(base, account)
    secret: str = session.get(TOTP_PATH).json()["meta"]["secret"]
    code = totp_code(secret)
    return Ready(
        account,
        session,
        lambda: session.post(TOTP_PATH, {"code": code}),
        [secret, code],
    )


def _totp_removed(base: str) -> Ready:
    account = verified_account()
    session, secrets = past_mfa(base, account)
    return Ready(account, session, lambda: session.delete(TOTP_PATH), secrets)


def _passkey_added(base: str) -> Ready:
    account = verified_account()
    session = signed_in(base, account)
    credential = new_passkey().register(creation_options(session))
    return Ready(
        account,
        session,
        lambda: post_registration(session, credential, PASSKEY_NAME),
        [str(credential["id"])],
    )


def _passkey_removed(base: str) -> Ready:
    account = verified_account()
    session = past_passkey(base, account)
    return Ready(account, session, lambda: remove_every_passkey(session, account), [])


def remove_every_passkey(session: HeadlessSession, account: "_User") -> Any:
    ids = [public_passkey_id(passkey) for passkey in passkeys(account)]
    return session.delete_json(PASSKEY_PATH, {"authenticators": ids})


def _recovery_codes_made(base: str) -> Ready:
    account = verified_account()
    session, secrets = past_mfa(base, account)
    return Ready(account, session, lambda: session.post(CODES_PATH, {}), secrets)


def _provider_connected(base: str) -> Ready:
    account = verified_account()
    session = signed_in(base, account)
    started = redirect_to_provider(session, process="connect")
    return Ready(
        account,
        session,
        lambda: provider_answers(session, started["Location"], uid=int(UID)),
        [UID],
    )


def _provider_disconnected(base: str) -> Ready:
    account = verified_account()
    SocialAccount.objects.create(user=account, provider="dummy", uid=UID)
    session = signed_in(base, account)
    sent = {"provider": "dummy", "account": UID}
    return Ready(
        account, session, lambda: session.delete_json(PROVIDERS_PATH, sent), [UID]
    )


_READY: dict[str, Callable[[str], Ready]] = {
    "password_changed": _password_changed,
    "password_set": _password_set,
    "password_reset": _password_reset,
    "totp_added": _totp_added,
    "totp_removed": _totp_removed,
    "passkey_added": _passkey_added,
    "passkey_removed": _passkey_removed,
    "recovery_codes_made": _recovery_codes_made,
    "provider_connected": _provider_connected,
    "provider_disconnected": _provider_disconnected,
}
# Every change on each client that has it: providers are browser only.
CHANGES = [
    (name, base)
    for name in _READY
    for base in ((BROWSER,) if name.startswith("provider") else (APP, BROWSER))
]


def ready(name: str, base: str) -> Ready:
    return _READY[name](base)
