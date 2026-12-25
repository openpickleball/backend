"""Signal receivers for Accounts (#100), connected in ``AccountsConfig``."""

from importlib import import_module
from typing import Any

from allauth.usersessions.models import UserSession
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpRequest

from apps.accounts.sessions import forget_session
from apps.notifications.subscriptions import delete_for_sessions


def forget_session_on_logout(
    sender: object, request: HttpRequest | None = None, **kwargs: Any
) -> None:
    """Delete the logged out session's ``UserSession`` row (its IP address
    and user agent) right away, not at the next sweep, and then the push
    subscriptions that session registered (ADR 0075). Django sends
    ``user_logged_out`` before it flushes the session; the flush then
    finds the session already gone."""
    session = getattr(request, "session", None)
    session_key = getattr(session, "session_key", None)
    if not session_key:
        return
    # The session's rows first, then its subscriptions, in one transaction
    # (the order ``register``'s re-check relies on, ADR 0075). The Django
    # session row goes here too, not only at the flush that follows, so a
    # registration that found no UserSession row also sees the sign-out.
    with transaction.atomic():
        session_pks = list(
            UserSession.objects.filter(session_key=session_key).values_list(
                "pk", flat=True
            )
        )
        import_module(settings.SESSION_ENGINE).SessionStore().delete(session_key)
        forget_session(session_key)
        delete_for_sessions(session_pks)


def lift_add_email_block(sender: object, **kwargs: Any) -> None:
    """allauth's refusal to add an address to an Account with MFA, lifted
    after a recent two-factor reauthentication (#464, ADR 0105).

    Connected to allauth's ``_add_email`` signal in place of
    ``allauth.mfa.signals.on_add_email``, which it calls first, so every
    rule there stays (``MFA_ALLOW_UNVERIFIED_EMAIL``, verification by
    code, and which Accounts have MFA). Only its ``add_email_blocked``
    refusal is handled, and only inside a request whose signed-in Account
    is the one adding the address: when that session's latest
    reauthentication, within ``ACCOUNT_REAUTHENTICATION_TIMEOUT``, was a
    second factor step (``reauthenticated_with_mfa``), the address is let
    through; otherwise allauth's ``ReauthenticationRequired`` makes its
    headless view answer the 401 reauthentication response, which lists
    the ``mfa_reauthenticate`` flow. Without such a request the refusal
    stands. The reauthentication check allauth runs after the input
    (``add_email``) still applies as before.
    """
    from allauth.core import context
    from allauth.core.exceptions import ReauthenticationRequired
    from allauth.mfa.signals import on_add_email

    from apps.accounts.mfa import reauthenticated_with_mfa

    try:
        on_add_email(sender, **kwargs)
    except ValidationError as error:
        if getattr(error, "code", None) != "add_email_blocked":
            raise
        request: HttpRequest | None = context.request
        user = kwargs.get("user")
        signed_in = getattr(request, "user", None)
        if (
            request is None
            or user is None
            or signed_in is None
            or not signed_in.is_authenticated
            or signed_in.pk is None
            or signed_in.pk != getattr(user, "pk", None)
        ):
            raise
        if reauthenticated_with_mfa(request.session, user):
            return
        raise ReauthenticationRequired from error
