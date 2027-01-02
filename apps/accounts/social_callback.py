"""A provider callback asks the provider with no transaction open (#177,
ADR 0151).

allauth's callback uses the login's state, asks the provider for a token,
and then signs in, connects, or holds a signup. OPEN gives the first and
the last step a transaction of their own, and none to the wait between
them, so a slow provider never holds a row that another request needs:

1. ``use_state_once`` reads and removes the state under a lock on the
   session row, and commits. Of two callbacks with one state, only one
   goes on to the provider.
2. ``complete_in_one_transaction`` does everything after the provider
   answered. It locks the Accounts first, then reads again what may have
   changed meanwhile. A failure writes nothing.

Lock order: the Accounts first. A callback touches a session row either
alone (step 1) or after the Accounts (step 2).

Both wrap an allauth function that every provider's callback calls through
its module (``install_callback_transactions``, ``AccountsConfig.ready``).
A session another request replaced or deleted raises ``UpdateError``, or
``SessionInterrupted`` from allauth's own save of the state, which
``apps.accounts.social_urls`` answers with ``error=unknown``.
"""

from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, Any

from allauth.headless.internal.authkit import AuthenticationStatus
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.providers.base.constants import AuthError
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.models import Session
from django.core.exceptions import (
    ObjectDoesNotExist,
    PermissionDenied,
    ValidationError,
)
from django.db import IntegrityError, transaction

from apps.accounts.social_adapter import is_provider_uid_conflict, lock_accounts

if TYPE_CHECKING:
    from allauth.socialaccount.models import SocialLogin
    from django.http import HttpRequest


def unread_session(request: "HttpRequest", key: str | None) -> None:
    """Give ``request`` a store with ``key`` that nothing has read.

    The session middleware saves a changed store again and deletes the
    cookie of an empty one. It leaves this one, and the cookie, alone.
    """
    request.session = type(request.session)(key)


def use_state_once(original: Callable[..., Any]) -> Callable[..., Any]:
    """allauth's ``unstash_state`` in its own transaction, under a lock on
    the session row and with the session read again under it."""

    @wraps(original)
    def unstash_state(request: "HttpRequest", **kwargs: Any) -> Any:
        key = request.session.session_key
        if key is None:
            return original(request, **kwargs)
        try:
            with transaction.atomic():
                rows = Session.objects.select_for_update(no_key=True)
                if not rows.filter(session_key=key).values_list("pk").first():
                    raise UpdateError
                unread_session(request, key)
                return original(request, **kwargs)
        finally:
            # allauth leaves the store marked changed, and the middleware
            # would then write it back after the provider answered.
            unread_session(request, key)

    return unstash_state


def _owner(sociallogin: "SocialLogin") -> int | None:
    """The Account the provider account is connected to now, if any."""
    from allauth.socialaccount.models import SocialAccount

    account = sociallogin.account
    owner: int | None = (
        SocialAccount.objects.filter(provider=account.provider, uid=account.uid)
        .values_list("user_id", flat=True)
        .first()
    )
    return owner


def _lock_and_read_again(
    request: "HttpRequest", sociallogin: "SocialLogin", key: str | None
) -> None:
    """Lock every Account the login can change, then drop what the request
    read before the provider was asked."""
    signed_in = request.user if request.user.is_authenticated else None
    owner = _owner(sociallogin)
    accounts = [] if owner is None else [owner]
    if signed_in is not None:
        accounts.append(signed_in.pk)
    lock_accounts(accounts)
    if _owner(sociallogin) != owner:
        # Connected, disconnected, or moved while this waited for the lock.
        raise PermissionDenied
    # Not locked: a request that ends the session after this check comes
    # after the login, as if it had arrived later.
    if key is None or not Session.objects.filter(session_key=key).exists():
        raise UpdateError
    unread_session(request, key)
    if signed_in is not None:
        # allauth's connect saves every field of the Account.
        try:
            signed_in.refresh_from_db()
        except ObjectDoesNotExist as error:
            raise UpdateError from error


def _refuse_if_nothing_began(request: "HttpRequest") -> None:
    """Raise when allauth returned a refusal: nobody is signed in, and no
    login or signup waits. The same test its headless caller makes after
    this returns, with the same ``error=unknown``."""
    status = AuthenticationStatus(request)
    if not (
        status.is_authenticated
        or status.has_pending_signup
        or status.get_pending_stage()
    ):
        raise ValidationError("The login was refused.", code=AuthError.UNKNOWN)


def complete_in_one_transaction(original: Callable[..., Any]) -> Callable[..., Any]:
    """allauth's ``complete_login`` in one transaction, Accounts first.

    With ``raises``, which the headless callbacks pass, most refusals leave
    allauth as an exception. The rest, such as an inactive Account's, are
    responses: ``_refuse_if_nothing_began`` turns those into one. So every
    refusal rolls back. After any exception the request has its session and
    Account as the database does.
    """

    @wraps(original)
    def complete_login(
        request: "HttpRequest", sociallogin: "SocialLogin", *args: Any, **kwargs: Any
    ) -> Any:
        key = request.session.session_key
        user = request.user
        try:
            with transaction.atomic():
                _lock_and_read_again(request, sociallogin, key)
                response = original(request, sociallogin, *args, **kwargs)
                if kwargs.get("raises"):
                    _refuse_if_nothing_began(request)
                session = request.session
                if session.modified and session.session_key == key:
                    # A login that waits (a second factor, a signup) keeps
                    # its session. Save it here: after the commit another
                    # request could end it first, a 400.
                    session.save()
                    session.modified = False
                return response
        except Exception as error:
            unread_session(request, key)
            request.user = user
            if isinstance(error, IntegrityError) and is_provider_uid_conflict(error):
                # Another Account connected the same provider account at the
                # same moment: allauth's answer when it already had.
                raise get_adapter().validation_error("connected_other") from error
            raise

    return complete_login


def install_callback_transactions() -> None:
    """Wrap both allauth functions once (``AccountsConfig.ready``).

    Every caller looks them up on their module, so no allauth code is
    copied. An upgrade that changes that would skip the wrappers:
    ``test_social_callback_overlap.py`` and ``test_social_callback.py``
    then fail.
    """
    from allauth.socialaccount.internal import flows, statekit

    if not hasattr(statekit.unstash_state, "__wrapped__"):
        statekit.unstash_state = use_state_once(statekit.unstash_state)
    if not hasattr(flows.login.complete_login, "__wrapped__"):
        flows.login.complete_login = complete_in_one_transaction(
            flows.login.complete_login
        )
