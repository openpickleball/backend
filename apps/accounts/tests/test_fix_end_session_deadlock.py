"""Removing a method or resetting the password never deadlocks with ending a
session (issue #833).

Both hold the Account's row while they end its sessions. Ending a session
from the session list used to delete the session's row first, and needed the
Account only at commit, for its Audit Event's foreign key check. ``FOR
UPDATE`` on the Account refuses that check, so each waited for the other and
the database ended one with an error. Ending a session now takes the Account
first, so the two run in turn. Each clash runs here in both orders, with the
other request in a real transaction of its own. Made-up data only.
"""

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from allauth.mfa.models import Authenticator

from apps.accounts import mfa_views, session_views
from apps.accounts.sessions import end_sessions_by_player
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    RESET_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    PASSKEY_PATH,
    REAUTHENTICATE_PATH,
    passkeys,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
)
from apps.accounts.tests.social_overlap import (
    EMAIL,
    a_request_waits,
    is_signed_in,
    remove_audit_rows,
    verified_player,
)
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.tests.admin_overlap import in_thread

pytestmark = pytest.mark.django_db(transaction=True)

# The longest any request here waits for the other one to get in place.
WAIT_SECONDS = 10.0


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


def _until(holds: Callable[[], bool]) -> bool:
    """Whether ``holds`` came true within ``WAIT_SECONDS``."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if holds():
            return True
        time.sleep(0.02)
    return False


class EndsASession:
    """A player ending another of their sessions while a second request for
    the same Account runs.

    ``meet`` starts it on its own thread, and returns once it has deleted
    the session's row or waits on a lock. After the delete, it commits only
    when the second request waits, which is the moment of the clash.
    """

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, player: HeadlessSession, ended: str
    ) -> None:
        self.player = player
        self.ended = ended
        self.deleted = threading.Event()
        self.other_waited: list[bool] = []
        self.outcome: list[object] = []
        monkeypatch.setattr(session_views, "end_sessions_by_player", self._delete)

    def _delete(self, *args: Any) -> None:
        end_sessions_by_player(*args)
        if self.deleted.is_set():
            # The second request, when it ends sessions from the list too.
            return
        self.deleted.set()
        self.other_waited.append(_until(a_request_waits))

    def _act(self) -> int:
        sent = {"sessions": [self.ended]}
        return int(self.player.delete_json("auth/sessions", sent).status_code)

    def meet(self) -> None:
        self.thread = in_thread(self._act, self.outcome)
        assert _until(lambda: self.deleted.is_set() or a_request_waits())

    def status(self) -> object:
        """What the request answered, or the exception it raised."""
        self.thread.join(30)
        assert not self.thread.is_alive()
        (outcome,) = self.outcome
        return outcome


def _ends_recorded() -> int:
    return AuditEvent.objects.filter(action=AuditAction.SESSION_END).count()


def _ids_of_others(session: HeadlessSession) -> list[str]:
    listed = session.get("auth/sessions").json()["data"]
    return [str(item["id"]) for item in listed if not item["is_current"]]


@dataclass(frozen=True)
class Clash:
    """A request that ends an Account's sessions, and what it must meet.

    ``module.ends_sessions`` is the call it ends them with. ``check`` says
    that its answer and what it changed are right.
    """

    player: HeadlessSession
    ended: HeadlessSession
    ended_id: str
    module: Any
    ends_sessions: str
    send: Callable[[], Any]
    check: Callable[[Any], None]


def _totp_removal(base: str) -> Clash:
    account = verified_player()
    secret = enroll_totp(account).secret
    player = HeadlessSession(base)
    assert player.mfa_login(EMAIL, totp_code(secret)).status_code == 200
    ended = HeadlessSession(BROWSER)
    assert ended.mfa_login(EMAIL, totp_code(secret, 1)).status_code == 200
    [ended_id] = _ids_of_others(player)
    remover = HeadlessSession(BROWSER)
    codes = Authenticator.objects.get(
        user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
    )
    first, second = codes.wrap().get_unused_codes()[:2]
    assert remover.mfa_login(EMAIL, first).status_code == 200
    assert remover.mfa_reauthenticate(second).status_code == 200

    def check(response: Any) -> None:
        assert response.status_code == 200, response.content
        assert not Authenticator.objects.filter(user_id=account.pk).exists()
        assert is_signed_in(remover)

    return Clash(
        player=player,
        ended=ended,
        ended_id=ended_id,
        module=mfa_views,
        ends_sessions="end_other_sessions",
        send=lambda: remover.delete("account/authenticators/totp"),
        check=check,
    )


def _passkey_removal(base: str) -> Clash:
    account = verified_player()
    passkey = stored_passkey(account)
    player, ended, remover = (HeadlessSession(b) for b in (base, BROWSER, BROWSER))
    for session in (player, ended):
        assert send_passkey(session, LOGIN_PATH, passkey).status_code == 200
    [ended_id] = _ids_of_others(player)
    assert send_passkey(remover, LOGIN_PATH, passkey).status_code == 200
    assert send_passkey(remover, REAUTHENTICATE_PATH, passkey).status_code == 200
    listed = remover.get("account/authenticators").json()["data"]
    removed = {"authenticators": [listed[0]["id"]]}

    def check(response: Any) -> None:
        assert response.status_code == 200, response.content
        assert passkeys(account) == []
        assert is_signed_in(remover)

    return Clash(
        player=player,
        ended=ended,
        ended_id=ended_id,
        module=mfa_views,
        ends_sessions="end_other_sessions",
        send=lambda: remover.delete_json(PASSKEY_PATH, removed),
        check=check,
    )


def _password_reset(base: str) -> Clash:
    account = verified_player()
    passkey = stored_passkey(account)
    player, ended = (HeadlessSession(b) for b in (base, BROWSER))
    for session in (player, ended):
        assert send_passkey(session, LOGIN_PATH, passkey).status_code == 200
    [ended_id] = _ids_of_others(player)
    resetter = HeadlessSession(BROWSER)
    asked = resetter.post("auth/password/request", {"email": EMAIL})
    assert asked.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    sent = {"key": key, "password": NEW_PASSWORD}

    def check(response: Any) -> None:
        # A reset answers signed out: it ends every session.
        assert response.status_code == 401, response.content
        account.refresh_from_db()
        assert account.check_password(NEW_PASSWORD)
        assert passkeys(account) == []

    return Clash(
        player=player,
        ended=ended,
        ended_id=ended_id,
        module=session_views,
        ends_sessions="end_all_sessions",
        send=lambda: resetter.post("auth/password/reset", sent),
        check=check,
    )


each_clash = pytest.mark.parametrize(
    "prepare",
    [_totp_removal, _passkey_removal, _password_reset],
    ids=["totp", "passkey", "reset"],
)


@each_clash
def test_the_other_request_waits_for_a_session_end(
    monkeypatch: pytest.MonkeyPatch, prepare: Callable[[str], Clash]
) -> None:
    clash = prepare(BROWSER)
    end = EndsASession(monkeypatch, clash.player, clash.ended_id)
    end.meet()

    response = clash.send()

    assert end.status() == 200
    assert end.other_waited == [True]
    clash.check(response)
    assert _ends_recorded() == 1
    assert not is_signed_in(clash.ended)
    assert not is_signed_in(clash.player)


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
@each_clash
def test_a_session_ended_while_its_request_waited_ends_nothing(
    monkeypatch: pytest.MonkeyPatch, prepare: Callable[[str], Clash], base: str
) -> None:
    clash = prepare(base)
    end = EndsASession(monkeypatch, clash.player, clash.ended_id)
    ends_sessions = getattr(clash.module, clash.ends_sessions)

    def meet_then_end(*args: Any) -> None:
        end.meet()
        ends_sessions(*args)

    monkeypatch.setattr(clash.module, clash.ends_sessions, meet_then_end)

    response = clash.send()

    # The other request ended the player's session: signed out.
    assert end.status() == 401
    clash.check(response)
    assert _ends_recorded() == 0
    assert not is_signed_in(clash.ended)
    assert not is_signed_in(clash.player)


@pytest.mark.parametrize("one_left", [False, True], ids=["none_left", "one_left"])
def test_a_session_another_request_ended_is_not_recorded_again(
    monkeypatch: pytest.MonkeyPatch, one_left: bool
) -> None:
    verified_player()
    player, ended, second, spare = (HeadlessSession(BROWSER) for _ in range(4))
    assert player.login(EMAIL).status_code == 200
    assert ended.login(EMAIL).status_code == 200
    [ended_id] = _ids_of_others(player)
    chosen = [ended_id]
    if one_left:
        assert spare.login(EMAIL).status_code == 200
        chosen += [sid for sid in _ids_of_others(player) if sid != ended_id]
    assert second.login(EMAIL).status_code == 200
    end = EndsASession(monkeypatch, player, ended_id)
    end.meet()

    response = second.delete_json("auth/sessions", {"sessions": chosen})

    assert end.status() == 200
    assert end.other_waited == [True]
    assert response.status_code == 200, response.content
    listed = [item["id"] for item in response.json()["data"]]
    assert len(listed) == 2
    assert not set(chosen) & set(listed)
    # One for each session that ended, whichever request ended it.
    assert _ends_recorded() == len(chosen)
    assert is_signed_in(player)
    assert is_signed_in(second)
