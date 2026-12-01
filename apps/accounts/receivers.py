"""Signal receivers for Accounts (#100), connected in ``AccountsConfig``."""

from typing import Any

from django.db import transaction
from django.http import HttpRequest

from apps.accounts.sessions import forget_session
from apps.notifications.subscriptions import delete_for_sessions


def forget_session_on_logout(
    sender: object, request: HttpRequest | None = None, **kwargs: Any
) -> None:
    """Delete the logged out session's ``UserSession`` row (its IP address
    and user agent) right away, not at the next sweep, and the push
    subscription that session registered (ADR 0075), first, while the row
    still links it. Django sends ``user_logged_out`` before it flushes the
    session."""
    session = getattr(request, "session", None)
    session_key = getattr(session, "session_key", None)
    # One transaction, so the session row stays locked from the
    # subscription delete to its own delete, and no registration by the
    # session lands in between.
    with transaction.atomic():
        if session_key:
            delete_for_sessions([session_key])
        forget_session(session_key)
