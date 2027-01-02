"""Changes to how an Account signs in are limited, since each one sends an
email (#976).

A player who reauthenticated once could make new recovery codes in a loop,
and so use up OPEN's email budget for the day. Now a method added and new
recovery codes count against an hourly limit for the Account. Those, every
two-factor removal, and every provider disconnect count against one for the
session. The password change has an hourly limit for the Account too. A
request over a limit gets allauth's own 429 and changes, records, and sends
nothing. A refused request does not count. Made-up data only.
"""

import time
from types import SimpleNamespace
from typing import Any

import pytest
from allauth.core.internal import ratelimit
from allauth.mfa.models import Authenticator
from django.conf import settings as django_settings
from django.core import mail

from apps.accounts.tests.factories import totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.passkey_flows import (
    signed_in,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.sign_in_changes import (
    CHANGES,
    CODES_PATH,
    TOTP_PATH,
    past_mfa,
    ready,
)
from apps.accounts.tests.test_sign_in_methods import _state
from apps.audit.models import AuditEvent
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

LIMITED = (
    "totp_added",
    "totp_removed",
    "passkey_added",
    "passkey_removed",
    "recovery_codes_made",
    "provider_disconnected",
)
PER_HOUR = 20
both_clients = pytest.mark.parametrize("base", [APP, BROWSER], ids=["app", "browser"])


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


def _limit(settings: Any, rate: str) -> None:
    settings.ACCOUNT_RATE_LIMITS = {
        **django_settings.ACCOUNT_RATE_LIMITS,
        "change_sign_in_method": rate,
    }


def _codes_seed(account: Any) -> Any:
    return Authenticator.objects.get(
        user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
    ).data


@both_clients
def test_new_recovery_codes_in_a_loop_stop_at_the_limit(base: str) -> None:
    account = verified_account()
    session, _ = past_mfa(base, account)
    mail.outbox.clear()
    events = AuditEvent.objects.count()

    accepted = [session.post(CODES_PATH, {}).status_code for _ in range(PER_HOUR)]
    seed = _codes_seed(account)
    refused = [session.post(CODES_PATH, {}) for _ in range(3)]

    assert accepted == [200] * PER_HOUR
    assert [r.status_code for r in refused] == [429] * 3
    assert refused[0].json() == {"status": 429}
    assert len(mail.outbox) == PER_HOUR
    assert AuditEvent.objects.count() == events + PER_HOUR
    assert _codes_seed(account) == seed


@pytest.mark.parametrize(("name", "base"), [c for c in CHANGES if c[0] in LIMITED])
def test_a_change_over_the_limit_does_nothing(
    name: str, base: str, settings: Any, counter_store: CounterStore
) -> None:
    change = ready(name, base)
    _limit(settings, "0/h/user")
    before = _state(change.account)
    events = AuditEvent.objects.count()
    mail.outbox.clear()

    response = change.act()

    assert response.status_code == 429
    assert response.json() == {"status": 429}
    assert _state(change.account) == before
    assert AuditEvent.objects.count() == events
    assert mail.outbox == []
    assert counter_store.refusals() == {"rate_limited:change_sign_in_method": 1}
    assert change.session.get("auth/session").status_code == 200


@both_clients
def test_the_changes_of_one_account_share_one_limit(base: str, settings: Any) -> None:
    session, _ = past_mfa(base, verified_account())
    other, _ = past_mfa(base, verified_account())
    _limit(settings, "1/h/user")

    assert session.post(CODES_PATH, {}).status_code == 200

    assert session.delete(TOTP_PATH).status_code == 429
    assert other.delete(TOTP_PATH).status_code == 200


@both_clients
def test_a_refused_request_does_not_count(base: str, settings: Any) -> None:
    account = verified_account()
    session = HeadlessSession(base)
    session.login(account.email)
    secret: str = session.get(TOTP_PATH).json()["meta"]["secret"]
    code = totp_code(secret)
    _limit(settings, "1/h/user")

    assert session.post(TOTP_PATH, {"code": code}).status_code == 401
    assert session.reauthenticate().status_code == 200
    wrong = f"{(int(code) + 1) % 1_000_000:06d}"
    assert session.post(TOTP_PATH, {"code": wrong}).status_code == 400
    # Nothing to remove: allauth answers 200 and changes nothing.
    assert session.delete(TOTP_PATH).status_code == 200
    assert session.post(CODES_PATH, {}).status_code == 400

    assert session.post(TOTP_PATH, {"code": code}).status_code == 200

    assert session.mfa_reauthenticate(totp_code(secret, 1)).status_code == 200
    assert session.delete(TOTP_PATH).status_code == 429


@both_clients
def test_password_changes_stop_at_an_hourly_limit(
    base: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = signed_in(base, verified_account())
    mail.outbox.clear()
    later = 0

    def now() -> float:
        return time.time() + later

    monkeypatch.setattr(
        ratelimit,
        "time",
        SimpleNamespace(time=now, monotonic=time.monotonic, sleep=time.sleep),
    )
    passwords = [PASSWORD, NEW_PASSWORD]
    answers = []
    for turn in range(PER_HOUR + 1):
        # One a minute and a second, so the limit per minute never stops it.
        later += 61
        sent = {
            "current_password": passwords[turn % 2],
            "new_password": passwords[(turn + 1) % 2],
        }
        answers.append(session.post("account/password/change", sent).status_code)

    assert answers == [200] * PER_HOUR + [429]
    assert len(mail.outbox) == PER_HOUR
