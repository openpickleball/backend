"""A person with console access removes a staff member's lost method (issue
#466, ADR 0158).

A password reset keeps a staff member's TOTP and passkeys, so someone who
lost the method and the recovery codes needs this. It is only for staff and
superusers, needs a typed reason, records one ``mfa.change`` per row with no
actor, and ends the Account's sessions, all or nothing. The runbook's own
commands are run here, so they cannot go stale. Made-up data only.
"""

import builtins
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from allauth.mfa.models import Authenticator
from django.core import mail
from django.core.cache import cache
from django.test import TestCase

from apps.accounts import passkeys as passkeys_module
from apps.accounts.passkeys import remove_lost_method
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    ready_for,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerFactory, OrganizerMemberFactory
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Lost the phone, confirmed on a video call"
RUNBOOK = Path(__file__).resolve().parents[3] / "docs" / "runbook.md"


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)
    cache.clear()


def _staff(**fields: Any) -> "_User":
    return verified_account(mfa=False, **{"is_staff": True, **fields})


def _types(account: "_User") -> list[str]:
    rows = Authenticator.objects.filter(user_id=account.pk).order_by("type")
    return [str(kind) for kind in rows.values_list("type", flat=True)]


def _add_codes(account: "_User") -> None:
    from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes

    RecoveryCodes.activate(account)


def _events(account: "_User") -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.MFA_CHANGE, target_object_id=str(account.pk)
        ).order_by("pk")
    )


def _assert_removed(events: list[AuditEvent], kinds: list[str]) -> None:
    assert [event.after for event in events] == [
        {"change": "removed", "type": kind} for kind in kinds
    ]
    assert {event.actor_user_id for event in events} == {None}
    assert {event.reason for event in events} == {REASON}


@pytest.mark.parametrize("power", ["is_staff", "is_superuser"])
def test_every_lost_passkey_goes_with_the_codes(power: str) -> None:
    account = verified_account(mfa=False, **{power: True})
    stored_passkey(account)
    stored_passkey(account)
    _add_codes(account)

    remove_lost_method(account.pk, "webauthn", REASON)

    assert _types(account) == []
    _assert_removed(_events(account), ["webauthn", "webauthn", "recovery_codes"])


def test_lost_totp_goes_and_a_passkey_keeps_the_codes() -> None:
    account = _staff()
    enroll_totp(account)
    stored_passkey(account)

    remove_lost_method(account.pk, "totp", REASON)

    assert _types(account) == ["recovery_codes", "webauthn"]
    _assert_removed(_events(account), ["totp"])


def test_an_inactive_staff_account_counts_too() -> None:
    account = _staff(is_active=False)
    enroll_totp(account)

    remove_lost_method(account.pk, "totp", REASON)

    assert _types(account) == []


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_every_session_ends(base: str) -> None:
    account = _staff()
    passkey = stored_passkey(account)
    sessions = [ready_for(base, account, passkey, LOGIN_PATH) for _ in range(2)]
    for session in sessions:
        assert send_passkey(session, LOGIN_PATH, passkey).status_code == 200
    bystander = _staff()
    other_key = stored_passkey(bystander)
    kept = HeadlessSession(base)
    assert send_passkey(kept, LOGIN_PATH, other_key).status_code == 200

    remove_lost_method(account.pk, "webauthn", REASON)

    for session in sessions:
        assert session.get("auth/session").status_code in (401, 410)
    assert kept.get("auth/session").status_code == 200


def _notified(account: "_User", kind: str) -> set[str]:
    """Who hears that ``account`` lost ``kind``, as an Organizer's admin."""
    organizer = OrganizerFactory.create()
    other = verified_account(mfa=False)
    enroll_totp(other)
    for member in (account, other):
        PlayerFactory.create(account=member)
        OrganizerMemberFactory.create(
            organizer=organizer, account=member, role=MemberRole.ADMIN
        )
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        remove_lost_method(account.pk, kind, REASON)
    # The staff member's own email is test_sign_in_notice.py's (#976).
    told = {to for message in mail.outbox for to in message.to} - {account.email}
    assert told <= {other.email}
    return told


def test_the_last_method_tells_the_other_admins_of_an_organizer() -> None:
    account = _staff()
    stored_passkey(account)

    assert len(_notified(account, "webauthn")) == 1


def test_a_method_that_is_not_the_last_tells_nobody() -> None:
    account = _staff()
    stored_passkey(account)
    enroll_totp(account)

    assert _notified(account, "webauthn") == set()


def _assert_nothing_happened(account: "_User", types: list[str]) -> None:
    assert _types(account) == types
    assert _events(account) == []


@pytest.mark.parametrize("reason", ["", "   "])
def test_a_blank_reason_is_refused(reason: str) -> None:
    account = _staff()
    stored_passkey(account)

    with pytest.raises(ValueError, match="reason"):
        remove_lost_method(account.pk, "webauthn", reason)

    _assert_nothing_happened(account, ["webauthn"])


@pytest.mark.parametrize("kind", ["recovery_codes", "passkey", ""])
def test_any_other_kind_is_refused(kind: str) -> None:
    account = _staff()
    enroll_totp(account)

    with pytest.raises(ValueError, match="totp"):
        remove_lost_method(account.pk, kind, REASON)

    _assert_nothing_happened(account, ["recovery_codes", "totp"])


def test_a_player_is_refused_and_not_named() -> None:
    player = verified_account(mfa=False)
    stored_passkey(player)

    with pytest.raises(ValueError, match="staff") as raised:
        remove_lost_method(player.pk, "webauthn", REASON)

    assert player.email not in str(raised.value)
    _assert_nothing_happened(player, ["webauthn"])


def test_an_unknown_account_is_refused() -> None:
    with pytest.raises(ValueError, match="staff"):
        remove_lost_method(0, "webauthn", REASON)


def test_nothing_to_remove_is_an_error() -> None:
    account = _staff()
    enroll_totp(account)

    with pytest.raises(ValueError, match="no webauthn"):
        remove_lost_method(account.pk, "webauthn", REASON)

    _assert_nothing_happened(account, ["recovery_codes", "totp"])


def test_a_failure_undoes_all_of_it(monkeypatch: pytest.MonkeyPatch) -> None:
    account = _staff()
    passkey = stored_passkey(account)
    session = HeadlessSession(BROWSER)
    assert send_passkey(session, LOGIN_PATH, passkey).status_code == 200

    def fail(*args: Any) -> None:
        raise RuntimeError("made up")

    monkeypatch.setattr(passkeys_module, "end_sessions_from_console", fail)

    with pytest.raises(RuntimeError, match="made up"):
        remove_lost_method(account.pk, "webauthn", REASON)

    _assert_nothing_happened(account, ["webauthn"])
    assert session.get("auth/session").status_code == 200


def test_the_runbooks_commands_work(monkeypatch: pytest.MonkeyPatch) -> None:
    text = RUNBOOK.read_text()
    section = text[text.index("### A staff member lost") :].split("\n### ")[0]
    blocks = re.findall(r"```python\n(.*?)```", section, re.DOTALL)
    assert len(blocks) == 1
    account = _staff()
    stored_passkey(account)
    monkeypatch.setattr(builtins, "input", lambda prompt="": account.email)

    exec(blocks[0], {})  # noqa: S102 - the repository's own runbook

    assert _types(account) == []
    [event] = _events(account)
    assert event.after == {"change": "removed", "type": "webauthn"}
    assert event.actor_user_id is None
    assert event.reason
