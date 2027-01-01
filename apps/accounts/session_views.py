"""allauth's headless views for sessions and passwords, with OPEN's rules
(#100, ADR 0047).

``headless_urlpatterns()`` serves these at allauth's paths, for both
clients, ahead of allauth's URLconf.

- ``SessionsView`` (``auth/sessions``): lists the player's sessions with
  an opaque id (``public_session_id``), never the row id, and ends the
  sessions the player names by those ids, recording one ``session.end``
  Audit Event per session in the transaction that ends them. That
  transaction locks the Account before any session's row (#833).
- ``ChangePasswordView`` (``account/password/change``): allauth's change
  or first set, then one ``password.change`` Audit Event (``method``
  ``change`` or ``set``) and the end of the Account's
  other sessions and app tokens, all in one transaction that locks the
  Account first. The session that made the change stays signed in. A
  change whose session ended, or whose Account got another password or
  was deactivated, while it waited for that lock is refused with 401
  (#859). Each accepted change counts against an hourly limit for the
  Account (``password_changed``, #976), since it sends an email. Wrong
  requests count only against allauth's limit per minute.
- ``ResetPasswordView`` (``auth/password/reset``): the key checked again
  once the Account is locked, so that one key resets one time (#768), the
  removal of every provider account (audited, ADR 0151), allauth's reset,
  which would delete some of them unaudited (#974), then one
  ``password.change`` Audit Event, the removal of every passkey (audited,
  ADR 0056; staff and superusers keep theirs, #466, ADR 0158), and the
  end of every session of the Account, in one transaction. One provider
  account stays when the Account had no password and the reset came from
  a browser signed in through it (``provider_proven_by_session``, #768).
  It answers after the sessions ended, so a session signed in to the
  Account is told it is signed out.

Each change and reset that succeeds sends the player one email about
everything it changed, once it commits (``apps.accounts.sign_in_notice``,
#976).

A refused input changes nothing and records nothing: allauth answers it
before ``post`` runs, and ``ResetPasswordView`` answers a key that no
longer holds under the lock the same way, before it writes anything. A
request whose session ended while it waited gets
``apps.accounts.ended_session``'s answer, which leaves the cookie alone.
"""

from typing import TYPE_CHECKING, Any, ClassVar, cast

from allauth.account.internal.flows.logout import logout
from allauth.core import ratelimit
from allauth.headless.account.inputs import ResetPasswordKeyInput
from allauth.headless.account.views import (
    ChangePasswordView as BaseChangePasswordView,
)
from allauth.headless.account.views import ResetPasswordView as BaseResetPasswordView
from allauth.headless.base.response import APIResponse, AuthenticationResponse
from allauth.headless.internal.restkit import inputs
from allauth.headless.usersessions.views import SessionsView as BaseSessionsView
from allauth.usersessions.models import UserSession
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.accounts.ended_session import ended_session_answer
from apps.accounts.passkeys import remove_passkeys_after_reset
from apps.accounts.sessions import (
    end_all_sessions,
    end_other_sessions,
    end_sessions_by_player,
    public_session_id,
    sessions_by_public_id,
    signed_in_account,
)
from apps.accounts.sign_in_notice import one_notice
from apps.accounts.social_adapter import (
    disconnect_providers_after_reset,
    lock_account,
    provider_proven_by_session,
)
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.notifications.subscriptions import follow_session_key

if TYPE_CHECKING:
    from django.contrib.auth.models import _User
    from django.http import HttpRequest, HttpResponse, HttpResponseBase

# Fixed text: never the id that was sent.
_UNKNOWN_SESSION = "Select sessions from your session list."


def _account(user: object) -> "_User":
    """The Account itself, not Django's lazy ``request.user``."""
    return cast("_User", getattr(user, "_wrapped", user))


class SelectSessionsInput(inputs.Input):
    """The sessions to end: a list of ids from the player's session list.

    An id that is not one of the Account's sessions, another Account's
    included, refuses the whole request with one fixed message.
    """

    def __init__(self, *args: Any, user: "_User", **kwargs: Any) -> None:
        self.user = user
        super().__init__(*args, **kwargs)

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        sent = self.data.get("sessions")
        if (
            not isinstance(sent, list)
            or not sent
            or not all(isinstance(value, str) for value in sent)
        ):
            raise ValidationError(_UNKNOWN_SESSION, code="invalid")
        known = sessions_by_public_id(self.user)
        if any(value not in known for value in sent):
            raise ValidationError(_UNKNOWN_SESSION, code="invalid")
        cleaned["sessions"] = [known[value] for value in dict.fromkeys(sent)]
        return cleaned


class SessionsResponse(APIResponse):
    """allauth's session list, each session by its public id."""

    def __init__(self, request: "HttpRequest", sessions: list[UserSession]) -> None:
        super().__init__(
            request,
            data=[
                {
                    "user_agent": row.user_agent,
                    "ip": row.ip,
                    "created_at": row.created_at.timestamp(),
                    "is_current": row.is_current(),
                    "id": public_session_id(row),
                }
                for row in sessions
            ],
        )


class SessionsView(BaseSessionsView):
    """allauth's session list and end, by public ids, audited."""

    input_class: ClassVar[dict[str, type[inputs.Input]]] = {
        "DELETE": SelectSessionsInput
    }

    def delete(
        self, request: "HttpRequest", *args: Any, **kwargs: Any
    ) -> "HttpResponseBase":
        """End the chosen sessions, with the Account locked first.

        An MFA method removal and a password reset hold the Account while
        they end its sessions, so taking a session's row before the Account
        could deadlock with them (#833). This request may wait for one of
        them, so what it read before the lock is read again. If its own
        session has ended it ends nothing and answers signed out, leaving
        the session cookie alone: the browser may hold a newer session by
        now, as after its own password change. A chosen session that a
        request holding the Account ended is not recorded again.
        """
        account = _account(request.user)
        with transaction.atomic():
            lock_account(account.pk)
            key = request.session.session_key
            live = bool(key and request.session.exists(key))
            if live:
                chosen = [row.pk for row in self.input.cleaned_data["sessions"]]
                left = UserSession.objects.filter(user_id=account.pk).in_bulk(chosen)
                end_sessions_by_player(
                    request, account, [left[pk] for pk in chosen if pk in left]
                )
        if not live:
            return ended_session_answer(request)
        if request.user.is_authenticated:
            return self._respond_session_list()
        ended: HttpResponseBase = AuthenticationResponse(request)
        return ended

    def _respond_session_list(self) -> SessionsResponse:
        account = _account(self.request.user)
        return SessionsResponse(
            self.request, UserSession.objects.purge_and_list(account)
        )


class ChangePasswordView(BaseChangePasswordView):
    """allauth's password change, audited, ending the other sessions."""

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        """Change or set the password, with the Account locked first.

        This request may wait for one that ends its session or changes the
        Account, so both are read again under the lock (#859). A session
        that ended, a password that changed, or an Account no longer active
        writes nothing and answers signed out. allauth saves every field of
        the Account, so it gets the one read under the lock. Over the hourly
        limit (``password_changed``, #976) it answers allauth's 429 and writes
        nothing.
        """
        loaded = _account(request.user)
        with transaction.atomic():
            lock_account(loaded.pk)
            # The loaded Account's hash, not the session's: checking the
            # current password may have stored the same password again with
            # a newer hasher, which the session's hash no longer matches.
            # The loaded one is what that check was made against.
            account = signed_in_account(
                request, loaded.pk, auth_hash=loaded.get_session_auth_hash()
            )
            if account is None:
                return ended_session_answer(request)
            request.user = account
            # Only an accepted change counts: wrong requests from a stolen
            # session must not stop the player's own (#976).
            limited = ratelimit.consume_or_429(request, action="password_changed")
            if limited is not None:
                return cast("HttpResponse", limited)
            # No current password is allauth's set path (a first password).
            method = (
                "change" if self.input.cleaned_data.get("current_password") else "set"
            )
            old_key = request.session.session_key
            response: HttpResponse = super().post(request, *args, **kwargs)
            record_event(
                action=AuditAction.PASSWORD_CHANGE,
                actor=account,
                target=account,
                after={"method": method},
            )
            # The change cycles this session's key: its push subscription
            # follows, before the old key's row ends with the others.
            follow_session_key(account.pk, old_key, request.session.session_key)
            end_other_sessions(request, account)
        return response


class ResetPasswordView(BaseResetPasswordView):
    """allauth's password reset from a key, audited, ending every session."""

    def post(self, request: "HttpRequest", *args: Any, **kwargs: Any) -> "HttpResponse":
        with transaction.atomic():
            # allauth checked the key before this lock. A reset, a password
            # change, or a login that committed since makes it invalid, so
            # check it again: one key never resets twice (#768).
            lock_account(self.input.user.pk)
            checked = ResetPasswordKeyInput({"key": self.input.cleaned_data["key"]})
            if not checked.is_valid():
                refused: HttpResponse = self.handle_invalid_input(checked)
                return refused
            # The Account as read under the lock, for allauth to save.
            self.input.user = checked.user
            account = cast("_User", checked.user)
            # One email for everything this reset changes (#976).
            with one_notice():
                # Before the reset below sets the password: this reads whether
                # the Account had one.
                keep = provider_proven_by_session(request, account, client=self.client)
                # A provider account someone connected with the old password
                # goes (#176, decision 3, ADR 0151), except the one a player
                # with no password is signed in with here (#768). Before
                # allauth's reset, which deletes them itself, with no Audit
                # Event, for an Account that never signed in and has no
                # verified address (#974).
                disconnect_providers_after_reset(account, keep=keep)
                super().post(request, *args, **kwargs)
                record_event(
                    action=AuditAction.PASSWORD_CHANGE,
                    actor=account,
                    target=account,
                    after={"method": "reset"},
                )
                # A passkey someone added with the old password goes too
                # (#117, ADR 0056). Staff keep theirs (#466, ADR 0158).
                remove_passkeys_after_reset(account)
            end_all_sessions(request, account)
            if getattr(request.user, "pk", None) == account.pk:
                # Signed in to this Account without a user session row:
                # that session ends too.
                logout(request)
        # Built after the sessions ended, so a reset from a session signed
        # in to this Account answers signed out.
        answer: HttpResponse = AuthenticationResponse(request)
        return answer
