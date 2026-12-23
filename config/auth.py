"""Account authentication for OPEN API operations (issue #30).

`account_auth` accepts either of allauth's two headless clients:

- the app client's session token, sent in the `X-Session-Token` header
  (no CSRF, since no cookie is involved), and
- the browser client's Django session cookie, with CSRF checked on unsafe
  methods (`SessionAuth`, a subclass of ninja's).

Pass it as an operation's or router's `auth`. The signed-in Account is in
`request.auth` (and `request.user`) as a plain Account instance, never
Django's lazy proxy, so a view can pass it straight to a service that
reads the actor's model class. A request that
neither one authenticates gets a 401 `ErrorResponse`
(`config/api_errors.py`), whatever its method. A signed-in session's
unsafe request without a valid CSRF token gets 403.

An Account that must have two-factor authentication
(``apps.accounts.mfa.mfa_required``: staff, superusers, moderators, and
owners of a production Partner Application) and has no method
(``has_mfa``), both read in one query (``mfa_status``), is refused with ``MFARequired``, a 403 with code
``mfa_required`` (issue #99, ADR 0043), on every operation either class
protects. It can still sign in and use allauth's endpoints, where it sets
up a method. An Account with a method counts only with a session that
passed the second factor (``session_passed_mfa``): a password-only
session, such as one made before the Account enrolled, gets the same
403. The check runs after authentication, so a request with no
Account still gets 401, and for a browser session after ninja's CSRF
check, so an unsafe request without its token still gets the CSRF 403.

An Account that has not accepted the current version of each agreement
(``apps.accounts.agreements.agreements_pending``, #237, ADR 0082) is
then refused with ``AgreementsRequired``, a 403 with code
``agreements_required``, read in the MFA check's query. So the answers
keep their order: 401, then the CSRF 403, then ``mfa_required``, then
``agreements_required``. Staff are held too; the admin site is not.
``account_auth_unheld`` is the same two classes without the agreements
check (the MFA and CSRF checks stay). Only the operations ADR 0082 lists
use it: ``get_current_account``, ``delete_current_account``,
``request_data_export``, ``download_data_export``, ``get_agreements``,
and ``accept_agreements``. A test lists them, so a new one is a visible
change. allauth's own endpoints are not behind either list.

`require_step_up(request)` (#232, ADR 0057) refuses an operation with
403 ``reauthentication_required`` (``STEP_UP_MESSAGE`` for an Account with
MFA, the general reauthentication text for one without) unless the
session behind the request took a second factor step (any
authentication step, for an Account without MFA) within
``ORGANIZER_STEP_UP_SECONDS``. Organizer and Club admin changes, the
results file upload, and the upload's preview (#760) call it.

`auth_session(request)` returns the session behind the request's
authentication: the session the `X-Session-Token` names for the app
client, `request.session` for the browser client. A view that reads or
changes a session value (the signup details, ADR 0017) uses it. The browser
session is saved by Django's middleware; a view that changes the token
session saves it itself (`save()` keeps its key, so the token still works).
"""

import time
from types import SimpleNamespace
from typing import Any, cast

from allauth.account.internal.flows.reauthentication import (
    did_recently_reauthenticate,
)
from allauth.headless.contrib.ninja.security import XSessionTokenAuth
from allauth.headless.internal.sessionkit import authenticate_by_x_session_token
from allauth.usersessions.internal import usersessionkit
from django.conf import settings
from django.contrib.sessions.backends.base import SessionBase
from django.http import HttpRequest
from ninja.errors import HttpError
from ninja.security import SessionAuth as NinjaSessionAuth

from apps.accounts.agreements import agreements_pending
from apps.accounts.mfa import (
    has_mfa,
    last_authenticated_at,
    last_mfa_at,
    mfa_status,
    session_passed_mfa,
)

# Where SessionTokenAuth keeps the token's session on the request.
_TOKEN_SESSION_ATTRIBUTE = "open_token_session"  # noqa: S105 - an attribute name

MFA_REQUIRED_STATUS = 403
MFA_REQUIRED_MESSAGE = (
    "Two-factor authentication is required: set it up, or sign in with it, to continue."
)


AGREEMENTS_REQUIRED_STATUS = 403
AGREEMENTS_REQUIRED_MESSAGE = (
    "Accept the current Terms of Service and Privacy Policy to continue."
)


class MFARequired(HttpError):
    """The Account must set up two-factor authentication first (403).

    Fixed text: never which rule made it required.
    """

    def __init__(self) -> None:
        super().__init__(MFA_REQUIRED_STATUS, MFA_REQUIRED_MESSAGE)


class AgreementsRequired(HttpError):
    """The Account must accept the current agreement versions first (403,
    #237, ADR 0082).

    Fixed text. The client reads ``get_agreements`` and sends
    ``accept_agreements``.
    """

    def __init__(self) -> None:
        super().__init__(AGREEMENTS_REQUIRED_STATUS, AGREEMENTS_REQUIRED_MESSAGE)


REAUTHENTICATION_REQUIRED_STATUS = 403
REAUTHENTICATION_REQUIRED_MESSAGE = (
    "Confirm your password or a two-factor code again, then retry."
)


STEP_UP_MESSAGE = "Confirm your two-factor method again, then retry."


class ReauthenticationRequired(HttpError):
    """The operation needs a recent reauthentication (403, #116).

    Fixed text. The client reauthenticates through allauth
    (``auth/reauthenticate`` with the password, or ``auth/2fa/reauthenticate``
    with a code) and sends the request again. The step-up (#232) passes
    ``STEP_UP_MESSAGE``, since only a second factor step (a code or a
    passkey) satisfies it for an Account with MFA.
    """

    def __init__(self, message: str = REAUTHENTICATION_REQUIRED_MESSAGE) -> None:
        super().__init__(REAUTHENTICATION_REQUIRED_STATUS, message)


def recently_reauthenticated(request: HttpRequest) -> bool:
    """Whether the request's Account reauthenticated within
    ``ACCOUNT_REAUTHENTICATION_TIMEOUT``.

    allauth's own check, run on the session behind the request's
    authentication (``auth_session``), so it works for both clients: the
    app client's reauthentication is recorded in its token's session. A
    login alone does not count, only allauth's reauthentication flows.
    """
    view = SimpleNamespace(user=request.auth, session=auth_session(request))  # type: ignore[attr-defined]
    return bool(did_recently_reauthenticate(cast("HttpRequest", view)))


def require_recent_reauthentication(request: HttpRequest) -> None:
    """Raise ``ReauthenticationRequired`` unless ``recently_reauthenticated``."""
    if not recently_reauthenticated(request):
        raise ReauthenticationRequired


def stepped_up(request: HttpRequest) -> bool:
    """Whether the request's session took a recent enough step (#232).

    For an Account with MFA, its latest second factor step (an MFA login,
    an MFA reauthentication, or enrollment: ``last_mfa_at``); for one
    without, its latest authentication record of any kind
    (``last_authenticated_at``). Recent means within
    ``ORGANIZER_STEP_UP_SECONDS``, read from the session behind the
    request (``auth_session``), so both clients work.
    """
    return _stepped_up(request, has_mfa(request.auth))  # type: ignore[attr-defined]


def _stepped_up(request: HttpRequest, enrolled: bool) -> bool:
    account = request.auth  # type: ignore[attr-defined]
    session = auth_session(request)
    if enrolled:
        last = last_mfa_at(session, account)
    else:
        last = last_authenticated_at(session, account)
    return last is not None and time.time() - last <= settings.ORGANIZER_STEP_UP_SECONDS


def require_step_up(request: HttpRequest) -> None:
    """Raise ``ReauthenticationRequired`` unless ``stepped_up``: with
    ``STEP_UP_MESSAGE`` for an Account with MFA, and the general
    ``REAUTHENTICATION_REQUIRED_MESSAGE`` for one without, which has no
    code to give. Call it before any lookup of the path's records, so the
    answer is the same for every well-formed code."""
    enrolled = has_mfa(request.auth)  # type: ignore[attr-defined]
    if not _stepped_up(request, enrolled):
        raise ReauthenticationRequired(
            STEP_UP_MESSAGE if enrolled else REAUTHENTICATION_REQUIRED_MESSAGE
        )


def require_mfa(
    account: Any, session: SessionBase | None, *, hold_for_agreements: bool = True
) -> Any:
    """``account``, or ``MFARequired`` (ADR 0043), then, when
    ``hold_for_agreements``, ``AgreementsRequired`` (ADR 0082).

    An Account with a method counts only with a ``session`` that passed
    the second factor (``session_passed_mfa``). One without a method is
    refused when it needs one (``mfa_required``). An Account past the MFA
    check is refused when it has an agreement to accept again. One query.
    """
    status = mfa_status(
        account, hold=agreements_pending() if hold_for_agreements else None
    )
    if status.enrolled:
        if session is None or not session_passed_mfa(session, account):
            raise MFARequired
    elif status.required:
        raise MFARequired
    if status.held:
        raise AgreementsRequired
    return account


class SessionTokenAuth(XSessionTokenAuth):
    """allauth's `X-Session-Token` auth, documented as a header API key.

    allauth's class names only the scheme type, which leaves its OpenAPI
    security scheme without the required `in` and `name`.
    ``hold_for_agreements=False`` skips the agreements check only
    (``account_auth_unheld``); the class name, the OpenAPI security
    scheme's name, stays the same.
    """

    openapi_in: str = "header"
    openapi_name: str = "X-Session-Token"
    openapi_description: str = (
        "OPEN app only. The session token of the OPEN app's app client, from a "
        "login at /_allauth/app/v1/. Partners use PartnerAuth."
    )

    def __init__(self, *, hold_for_agreements: bool = True) -> None:
        super().__init__()
        self.hold_for_agreements = hold_for_agreements

    def __call__(self, request: HttpRequest) -> Any | None:
        """allauth's check, keeping the token's session on the request.

        The same steps as allauth's ``__call__`` (with anonymous users and
        invalid tokens refused, its defaults), plus the session, which
        allauth's class drops. Set only when the token authenticates.
        """
        token = self.get_session_token(request)
        if not token:
            return None
        result = authenticate_by_x_session_token(token)
        if result is None or result.user is None:
            return None
        require_mfa(
            result.user,
            result.session,
            hold_for_agreements=self.hold_for_agreements,
        )
        usersessionkit.track_activity(request, user=result.user, session=result.session)
        request.user = result.user
        setattr(request, _TOKEN_SESSION_ATTRIBUTE, result.session)
        return result.user


class SessionAuth(NinjaSessionAuth):
    """ninja's session cookie auth, which checks CSRF only for a session.

    ninja's class checks CSRF before it looks for a signed-in user, so an
    unsafe request with no session at all is refused as a CSRF failure
    (403) instead of as unauthenticated (401). This one returns None when
    the request has no signed-in user (Django's auth backends leave an
    inactive Account's session signed out), and runs ninja's check, CSRF
    included, only when it has one. The name stays `SessionAuth`, the
    OpenAPI security scheme's name. ``hold_for_agreements=False`` skips
    the agreements check only (``account_auth_unheld``).
    """

    openapi_description: str = (
        "OPEN app only. The session cookie of the OPEN app's browser client, "
        "from a login at /_allauth/browser/v1/. Partners use PartnerAuth."
    )

    def __init__(self, *, hold_for_agreements: bool = True) -> None:
        super().__init__()
        self.hold_for_agreements = hold_for_agreements

    def __call__(self, request: HttpRequest) -> Any | None:
        if not request.user.is_authenticated:
            return None
        return super().__call__(request)

    def authenticate(self, request: HttpRequest, key: str | None) -> Any | None:
        """The signed-in Account itself, not Django's lazy ``request.user``.

        ``__call__`` already read ``is_authenticated``, which loaded the
        Account behind the proxy, so unwrapping it needs no query. It runs
        only for a signed-in user, after ninja's CSRF check.
        """
        return require_mfa(
            getattr(request.user, "_wrapped", request.user),
            getattr(request, "session", None),
            hold_for_agreements=self.hold_for_agreements,
        )


account_auth = [SessionTokenAuth(), SessionAuth()]
# Without the agreements hold (ADR 0082). Only the operations the module
# docstring lists may use it.
account_auth_unheld = [
    SessionTokenAuth(hold_for_agreements=False),
    SessionAuth(hold_for_agreements=False),
]


def auth_session(request: HttpRequest) -> SessionBase:
    """The session behind the request's authentication.

    The token's session when ``SessionTokenAuth`` authenticated the
    request, otherwise ``request.session`` (the browser client's cookie).
    """
    session: SessionBase | None = getattr(request, _TOKEN_SESSION_ATTRIBUTE, None)
    return session if session is not None else request.session
