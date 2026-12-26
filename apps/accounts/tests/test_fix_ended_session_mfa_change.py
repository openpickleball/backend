"""A two-factor change, or a provider disconnect, from a session that ended
while it waited is refused and changes nothing (#859).

These requests lock the Account first, and so may wait for the request that
ends their session. They went on with the session they had read before. The
session end runs here in a real transaction of its own. Made-up data only.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from django.conf import settings as django_settings
from django.contrib.auth.hashers import make_password

from apps.accounts.models import User
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    PASSKEY_PATH,
    REAUTHENTICATE_PATH,
    creation_options,
    new_passkey,
    post_registration,
    send_passkey,
    signed_in,
    stored_passkey,
    use_passkey_settings,
)
from apps.accounts.tests.social import PROVIDER_UID
from apps.accounts.tests.social_overlap import (
    EMAIL,
    answer_after,
    is_signed_in,
    other_session_id,
    remove_audit_rows,
    verified_player,
)
from apps.accounts.tests.test_fix_end_session_deadlock import EndsASession
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)

TOTP_PATH = "account/authenticators/totp"
CODES_PATH = "account/authenticators/recovery-codes"


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


@dataclass(frozen=True)
class Waiting:
    """A request ready to send, and another device of the same Account."""

    acting: HeadlessSession
    other_device: HeadlessSession
    send: Callable[[], Any]


def _totp_added(base: str) -> Waiting:
    account = verified_player()
    acting = signed_in(base, account)
    secret = acting.get(TOTP_PATH).json()["meta"]["secret"]
    return Waiting(
        acting,
        signed_in(BROWSER, account),
        lambda: acting.post(TOTP_PATH, {"code": totp_code(secret)}),
    )


def _passkey_added(base: str) -> Waiting:
    account = verified_player()
    acting = signed_in(base, account)
    credential = new_passkey().register(creation_options(acting))
    return Waiting(
        acting,
        signed_in(BROWSER, account),
        lambda: post_registration(acting, credential),
    )


def _with_codes(base: str) -> tuple[HeadlessSession, HeadlessSession, str]:
    """A session that just took a two-factor step, another device, and a
    recovery code nobody has used."""
    codes = enroll_totp(verified_player()).recovery_codes
    acting, other_device = HeadlessSession(base), HeadlessSession(BROWSER)
    assert acting.mfa_login(EMAIL, codes[0]).status_code == 200
    assert acting.mfa_reauthenticate(codes[1]).status_code == 200
    assert other_device.mfa_login(EMAIL, codes[2]).status_code == 200
    return acting, other_device, codes[3]


def _totp_removed(base: str) -> Waiting:
    acting, other_device, _ = _with_codes(base)
    return Waiting(acting, other_device, lambda: acting.delete(TOTP_PATH))


def _codes_made(base: str) -> Waiting:
    acting, other_device, _ = _with_codes(base)
    return Waiting(acting, other_device, lambda: acting.post(CODES_PATH, {}))


def _codes_viewed(base: str) -> Waiting:
    acting, other_device, _ = _with_codes(base)
    return Waiting(acting, other_device, lambda: acting.get(CODES_PATH))


def _reauthenticated(base: str) -> Waiting:
    acting, other_device, code = _with_codes(base)
    return Waiting(acting, other_device, lambda: acting.mfa_reauthenticate(code))


def _passkey_removed(base: str) -> Waiting:
    passkey = stored_passkey(verified_player())
    acting, other_device = HeadlessSession(base), HeadlessSession(BROWSER)
    for session in (acting, other_device):
        assert send_passkey(session, LOGIN_PATH, passkey).status_code == 200
    assert send_passkey(acting, REAUTHENTICATE_PATH, passkey).status_code == 200
    listed = acting.get("account/authenticators").json()["data"]
    sent = {"authenticators": [listed[0]["id"]]}
    return Waiting(acting, other_device, lambda: acting.delete_json(PASSKEY_PATH, sent))


def _provider_disconnected(base: str) -> Waiting:
    account = verified_player()
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    acting = signed_in(base, account)
    sent = {"provider": "dummy", "account": str(PROVIDER_UID)}
    return Waiting(
        acting,
        signed_in(BROWSER, account),
        lambda: acting.delete_json("account/providers", sent),
    )


_ON_BOTH = {
    "totp_added": _totp_added,
    "totp_removed": _totp_removed,
    "passkey_added": _passkey_added,
    "passkey_removed": _passkey_removed,
    "codes_made": _codes_made,
    "codes_viewed": _codes_viewed,
    "reauthenticated": _reauthenticated,
}
each_request = pytest.mark.parametrize(
    ("prepare", "base"),
    [
        pytest.param(prepare, base, id=f"{name}-{client}")
        for name, prepare in _ON_BOTH.items()
        for client, base in (("browser", BROWSER), ("app", APP))
    ]
    # The app client serves no provider paths.
    + [pytest.param(_provider_disconnected, BROWSER, id="provider_disconnected")],
)


def _methods() -> list[Any]:
    """Every stored method and provider account, the used codes included."""
    authenticators = Authenticator.objects.order_by("pk")
    return [
        *authenticators.values_list("pk", "type", "data", "last_used_at"),
        *SocialAccount.objects.order_by("pk").values_list("pk", "user_id", "uid"),
    ]


def _events() -> list[Any]:
    """The events these requests record. Preparing one may record some."""
    changed = (AuditAction.MFA_CHANGE, AuditAction.SOCIAL_DISCONNECT)
    events = AuditEvent.objects.filter(action__in=changed)
    return list(events.order_by("pk").values_list("pk", flat=True))


def _assert_refused(answer: Any) -> None:
    """Signed out, with the browser's cookie neither set nor deleted."""
    assert answer.status_code == 401, answer.content
    assert answer.json()["meta"]["is_authenticated"] is False
    assert django_settings.SESSION_COOKIE_NAME not in answer.cookies


@each_request
def test_a_request_from_a_session_that_ended_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, prepare: Callable[[str], Waiting], base: str
) -> None:
    waiting = prepare(base)
    acting_id = other_session_id(waiting.other_device)
    methods, events = _methods(), _events()
    end = EndsASession(monkeypatch, waiting.other_device, acting_id)
    end.meet()

    answer = waiting.send()

    assert end.status() == 200
    assert end.other_waited == [True]
    assert _methods() == methods
    assert _events() == events
    _assert_refused(answer)
    assert not is_signed_in(waiting.acting)
    assert is_signed_in(waiting.other_device)
    ends = AuditEvent.objects.filter(action=AuditAction.SESSION_END)
    assert ends.count() == 1


@pytest.mark.parametrize(
    "change",
    [{"password": make_password("a-third-made-up-Passw0rd-3")}, {"is_active": False}],
    ids=["password_changed", "deactivated"],
)
@pytest.mark.parametrize("prepare", [_totp_removed, _provider_disconnected])
def test_a_request_for_an_account_changed_meanwhile_changes_nothing(
    prepare: Callable[[str], Waiting], change: dict[str, Any]
) -> None:
    """The session's row is still there, and no longer signs in."""
    waiting = prepare(BROWSER)
    methods, events = _methods(), _events()

    answer = answer_after(
        waiting.send, lambda: User.objects.filter(email=EMAIL).update(**change)
    )

    assert _methods() == methods
    assert _events() == events
    _assert_refused(answer)
