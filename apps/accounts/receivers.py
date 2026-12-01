"""Signal receivers for Accounts (#100), connected in ``AccountsConfig``."""

from importlib import import_module
from typing import Any

from allauth.usersessions.models import UserSession
from django.conf import settings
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
