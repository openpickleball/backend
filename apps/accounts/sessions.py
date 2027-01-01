"""A player's sessions: lifetimes, listing, ending, and the sweep (#100,
ADR 0047).

Lifetimes. A signed-in session, a browser's cookie session or an app's
session token (the token is the session's key), ends
``SESSION_MAX_AGE_DAYS`` after login or ``SESSION_IDLE_DAYS`` after it
was last seen, whichever comes first. Both times live in the session
itself (``SESSION_STARTED_KEY``, ``SESSION_SEEN_KEY``, whole seconds
since the epoch), so there is no table. Last seen is written at most once
per ``SESSION_SEEN_REFRESH_SECONDS``, so a request rarely writes. Each
write also sets the session's own expiry (``set_expiry``) to the earlier
of the two ends, so Django's store refuses the session at that time
whatever the path, and the sweep deletes it. ``check_lifetime`` runs on
every path that reads a signed-in session: the browser middleware
(``SessionLifetimeMiddleware``), and the app token lookup
(``apps.accounts.token_strategy``), which both allauth's endpoints and
the OPEN API use. A signed-in session that has no times yet (made before
#100) gets them, as if it had just signed in.

A login that waits (for a second factor, or for its email) is not a
signed-in session, but it names an Account. When that Account is gone or
its password changed, the wait ends, but for the ones that must go on:
``check_lifetime`` settles that first (``settle_waiting_login``, #974).

An Account with any Organizer membership or Club Role uses the shorter
``ORGANIZER_SESSION_MAX_AGE_DAYS`` and ``ORGANIZER_SESSION_IDLE_DAYS``
(#232, ADR 0057). Whether it does is stored in the session
(``SESSION_SHORT_KEY``), read from the database at login and again when
last seen moves or the value is missing, never on every request. So a
membership gained mid-session applies at the next refresh, at most
``SESSION_SEEN_REFRESH_SECONDS`` later.

allauth's user sessions app (``allauth.usersessions``) keeps one
``UserSession`` row per signed-in session, created at login, with OPEN's
client IP (``AccountAdapter.get_client_ip``) and the user agent. Rows
last only while their session does: logout deletes the row
(``forget_session``), ending a session deletes it, and the sweep task
deletes the rows of sessions that expired or are gone.

Ids. allauth lists each row by its primary key and ends sessions by
those keys. OPEN's sessions view uses ``public_session_id`` instead, a
keyed hash of the session key, so no row id reaches the API (CLAUDE.md,
Public identifiers) and the session key, which is the app client's
token, cannot be recovered from it.
"""

import time
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from allauth.account.internal.stagekit import LOGIN_SESSION_KEY, clear_login
from allauth.account.internal.userkit import (
    get_user_auth_hash,
    matches_user_auth_hash,
)
from allauth.account.stages import EmailVerificationStage
from allauth.account.utils import url_str_to_user_pk
from allauth.usersessions.internal.flows import sessions as allauth_sessions
from allauth.usersessions.models import UserSession
from django.conf import settings
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.models import Session
from django.http import HttpRequest
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.notifications.subscriptions import delete_for_sessions

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.contrib.auth.models import _User

# When the session signed in and when it was last seen, in whole seconds
# since the epoch.
SESSION_STARTED_KEY = "open_session_started"
SESSION_SEEN_KEY = "open_session_seen"
# Whether the session's Account has an Organizer membership or a Club
# Role, so the shorter member lifetimes apply (#232). A bool.
SESSION_SHORT_KEY = "open_session_short"
_DAY = 86400

_ID_SALT = "apps.accounts.sessions.public_session_id"
# Hex characters of the keyed hash: 128 bits.
_ID_LENGTH = 32


def _ends(started: int, seen: int, *, short: bool = False) -> int:
    """When a session with these times ends, in seconds since the epoch.

    ``short`` picks the Organizer member and Club admin lifetimes (#232).
    """
    if short:
        max_age, idle = (
            settings.ORGANIZER_SESSION_MAX_AGE_DAYS,
            settings.ORGANIZER_SESSION_IDLE_DAYS,
        )
    else:
        max_age, idle = settings.SESSION_MAX_AGE_DAYS, settings.SESSION_IDLE_DAYS
    return min(started + max_age * _DAY, seen + idle * _DAY)


def _is_short(session: SessionBase) -> bool:
    return session.get(SESSION_SHORT_KEY) is True


def _set_times(session: SessionBase, started: int, seen: int) -> None:
    session[SESSION_STARTED_KEY] = started
    session[SESSION_SEEN_KEY] = seen
    session.set_expiry(
        datetime.fromtimestamp(_ends(started, seen, short=_is_short(session)), tz=UTC)
    )


def _holds_access_role(session: SessionBase) -> bool:
    """Whether the session's Account has any Organizer membership or Club
    Role, read from the database (#232). False with no Account."""
    # Imported here: apps.clubs imports this app's modules.
    from apps.clubs.models import ClubRole, OrganizerMember

    account_id = session.get(SESSION_KEY)
    if account_id is None:
        return False
    try:
        return bool(
            OrganizerMember.objects.filter(account_id=account_id).exists()
            or ClubRole.objects.filter(account_id=account_id).exists()
        )
    except (TypeError, ValueError):
        return False


def _note_short(session: SessionBase) -> None:
    session[SESSION_SHORT_KEY] = _holds_access_role(session)


def start_lifetime(session: SessionBase) -> None:
    """Start a signed-in session's clocks: at login. Notes whether the
    Account uses the shorter member lifetimes."""
    _note_short(session)
    now = int(time.time())
    _set_times(session, now, now)


def settle_waiting_login(session: SessionBase) -> None:
    """Bring a waiting login up to date before allauth reads it (#882, #974).

    allauth ends a waiting login whose ``user_auth_hash`` is not its
    Account's current one, and does not know the fallback secret keys. So
    a login that holds a fallback key's hash gets the current one and goes
    on.

    Any other difference means that the Account is gone, that its password
    changed, or that the login has no hash (made before allauth 65.23).
    allauth ends such a login, except here, at the ``verify_email`` step:
    allauth also makes a login with no Account there, for a sign-up with a
    taken address, and that one goes on waiting. The two must look alike,
    so this one becomes the same: it names no Account, and can sign in
    nobody.

    Both changes are made in the stored dict itself, which does not mark
    the session modified, and are worked out again on each read. A
    modified session would set the session cookie, which the answer to a
    taken address does not. A session saved for another reason keeps them.

    At any other step, a login whose Account is gone ends here. allauth
    would keep one that has no hash, because an Account that is gone has
    none either, and then fail on listing its methods. That marks the
    session modified, so it is saved.

    It reads the database only while a login that names an Account waits,
    and takes no lock. Never log the hash.
    """
    login = session.get(LOGIN_SESSION_KEY)
    if not isinstance(login, dict) or login.get("user_pk") is None:
        return
    pk = url_str_to_user_pk(login["user_pk"])
    account = get_user_model()._default_manager.filter(pk=pk).first()
    held = login.get("user_auth_hash")
    current = get_user_auth_hash(account)
    if current is not None and held == current:
        return
    if matches_user_auth_hash(account, held):
        login["user_auth_hash"] = current
        return
    stages = login.get("state", {}).get("stages", {})
    if stages.get("current") == EmailVerificationStage.key:
        login.update(user_pk=None, user_auth_hash=None, signal_kwargs=None)
    elif account is None:
        # allauth reads only the request's session, and an app token's
        # session is looked up before any request holds it.
        request = HttpRequest()
        request.session = session
        clear_login(request)


def check_lifetime(session: SessionBase, *, touch: bool = True) -> bool:
    """Whether ``session`` may still be used: False once it has ended.

    It first settles a waiting login (``settle_waiting_login``), which
    marks the session modified only when it ends the login.
    Beyond that, a session that is not signed in is not checked. One with
    no times, or times that are not whole numbers, gets fresh ones. Last
    seen moves when it is ``SESSION_SEEN_REFRESH_SECONDS`` old or more,
    which marks the session modified: the caller saves it. Whether the
    session is short is read from the database again then, and whenever
    the stored value is missing or not a bool, so a membership gained
    mid-session applies at the next refresh (#232).

    ``touch`` False is for a request nobody made by hand, a timed refresh of
    an Operations page (#806, ADR 0165, OD27): last seen stays where it is.
    The session ends at the same time as it would without that request.
    """
    settle_waiting_login(session)
    if SESSION_KEY not in session:
        return True
    started = session.get(SESSION_STARTED_KEY)
    seen = session.get(SESSION_SEEN_KEY)
    if not isinstance(started, int) or not isinstance(seen, int):
        start_lifetime(session)
        return True
    noted = not isinstance(session.get(SESSION_SHORT_KEY), bool)
    if noted:
        _note_short(session)
    now = int(time.time())
    if now >= _ends(started, seen, short=_is_short(session)):
        return False
    if now - seen >= settings.SESSION_SEEN_REFRESH_SECONDS:
        if not noted:
            short = _holds_access_role(session)
            # A membership gained since may end the session already: check
            # the short ends from the last seen time before this refresh.
            if now >= _ends(started, seen, short=short):
                return False
            if touch:
                session[SESSION_SHORT_KEY] = short
        if touch:
            _set_times(session, started, now)
            return True
    if noted:
        _set_times(session, started, seen)
    return True


def auth_hash_matches(account: "AbstractBaseUser", held: object) -> bool:
    """Whether ``held`` is ``account``'s session auth hash, so its password
    has not changed since ``held`` was noted. As in
    ``django.contrib.auth.get_user``, the fallback keys' hashes count."""
    if not isinstance(held, str) or not held:
        return False
    if constant_time_compare(held, account.get_session_auth_hash()):
        return True
    return any(
        constant_time_compare(held, fallback)
        for fallback in account.get_session_auth_fallback_hash()
    )


def signed_in_account(
    request: "HttpRequest", pk: int, *, auth_hash: str | None = None
) -> "_User | None":
    """The Account ``pk`` read again, or None when ``request``'s session no
    longer signs it in.

    Call it under the Account's lock: a request that waited for the lock
    loaded its Account and session before the wait. The Account must be
    active, the session's row must still exist, and the Account's password
    must be the one ``auth_hash`` was made from, by default the hash the
    session holds, as ``django.contrib.auth.get_user`` checks it (#859).
    Takes no lock itself.
    """
    account = get_user_model()._default_manager.filter(pk=pk, is_active=True).first()
    session = getattr(request, "session", None)
    if account is None or session is None:
        return None
    key = session.session_key
    if not key or not session.exists(key):
        return None
    held = session.get(HASH_SESSION_KEY) if auth_hash is None else auth_hash
    return account if auth_hash_matches(account, held) else None


def end_session(session: SessionBase) -> None:
    """Delete an ended session and its ``UserSession`` row."""
    key = session.session_key
    session.flush()
    forget_session(key)


def public_session_id(user_session: UserSession) -> str:
    """The id the API lists ``user_session`` by: a keyed hash of its key."""
    digest: str = salted_hmac(
        _ID_SALT, user_session.session_key, algorithm="sha256"
    ).hexdigest()
    return digest[:_ID_LENGTH]


def sessions_by_public_id(account: "_User") -> dict[str, UserSession]:
    """The Account's live user sessions, keyed by their public ids.

    Rows of sessions that are gone are purged first, so only a live
    session can be ended and audited.
    """
    return {
        public_session_id(row): row
        for row in UserSession.objects.purge_and_list(account)
    }


def end_sessions_by_player(
    request: "HttpRequest", account: "_User", sessions: Iterable[UserSession]
) -> None:
    """End ``sessions``, which the player chose, recording each.

    One ``session.end`` Audit Event per session, actor and target the
    Account, ``after`` only whether it was the current session: never
    its IP address, user agent, or key. Call it inside the change's
    ``transaction.atomic()``, with the Account's row locked first
    (``apps.accounts.social_adapter.lock_account``): a request that holds
    the Account may be about to delete the same sessions (#833). Ending the
    current session logs it out.
    The push subscriptions those sessions registered are deleted too
    (ADR 0075).
    """
    chosen = list(sessions)
    session_pks = [row.pk for row in chosen]
    for row in chosen:
        record_event(
            action=AuditAction.SESSION_END,
            actor=account,
            target=account,
            after={"current": row.is_current()},
        )
    allauth_sessions.end_sessions(request, chosen)
    # After the sessions' rows are gone, in the same transaction (ADR 0075).
    delete_for_sessions(session_pks)


def end_other_sessions(request: "HttpRequest", account: "_User") -> None:
    """End every session of ``account`` but the request's.

    Ends them through allauth's ``end_sessions``, then deletes the push
    subscriptions those sessions registered (ADR 0075).

    Only sessions with a ``UserSession`` row: one made before user
    sessions were installed has none. A password change also ends those,
    through Django's session auth hash. Only a timeout keeps a push
    subscription.
    """
    others = [
        row
        for row in UserSession.objects.filter(user_id=account.pk)
        if not row.is_current()
    ]
    # Ending a session clears its instance's pk, so take the ids first.
    session_pks = [row.pk for row in others]
    allauth_sessions.end_sessions(request, others)
    # Not a timeout, so the push subscriptions they registered go too,
    # after the sessions' rows (ADR 0075).
    delete_for_sessions(session_pks)


def end_all_sessions(request: "HttpRequest", account: "_User") -> None:
    """End every session of ``account`` that has a ``UserSession`` row, and
    delete the push subscriptions they registered (ADR 0075)."""
    rows = list(UserSession.objects.filter(user_id=account.pk))
    session_pks = [row.pk for row in rows]
    allauth_sessions.end_sessions(request, rows)
    delete_for_sessions(session_pks)


def end_sessions_from_console(account_id: int) -> None:
    """``end_all_sessions`` with no request, for a person at the console
    (``apps.accounts.passkeys.remove_lost_method``)."""
    rows = list(UserSession.objects.filter(user_id=account_id))
    session_pks = [row.pk for row in rows]
    for row in rows:
        # Deletes the Django session and the row.
        row.end()
    delete_for_sessions(session_pks)


def end_sessions_after_password_change(
    request: "HttpRequest", account: "_User", old_key: str | None
) -> None:
    """End sessions after a password change outside allauth (the admin).

    Django cycles the acting session's key in both cases (its set-password
    view does so even for another Account's password), so the acting
    session's row first follows the new key. Then, for the Account's own
    change, its other sessions end; for staff setting another Account's
    password, every session of that Account ends. Call it inside the
    change's ``transaction.atomic()``.
    """
    session = getattr(request, "session", None)
    key = getattr(session, "session_key", None)
    if old_key and key and old_key != key:
        UserSession.objects.filter(user_id=request.user.pk, session_key=old_key).update(
            session_key=key
        )
    if getattr(request.user, "pk", None) == account.pk:
        end_other_sessions(request, account)
    else:
        end_all_sessions(request, account)


def forget_session(session_key: str | None) -> None:
    """Delete the ``UserSession`` row of a session that ended, if any.

    The row is deleted as an instance (its key is unique, so at most one),
    which never touches a push subscription: their link to it is soft.
    """
    if session_key:
        row = UserSession.objects.filter(session_key=session_key).first()
        if row is not None:
            row.delete()


def sweep_user_sessions() -> int:
    """Delete expired sessions, then every ``UserSession`` row whose
    session is gone or expired. Returns how many rows it deleted.

    Sessions use Django's database engine (the default ``SESSION_ENGINE``).
    """
    now = timezone.now()
    Session.objects.filter(expire_date__lte=now).delete()
    live = Session.objects.filter(expire_date__gt=now).values("session_key")
    deleted, _ = UserSession.objects.exclude(session_key__in=live).delete()
    return int(deleted)
