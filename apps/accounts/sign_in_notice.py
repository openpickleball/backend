"""The email about a change to how an Account signs in (#976, ADR 0182).

``note_change`` receives ``sign_in_method_changed``
(``apps.accounts.sign_in_methods``) inside the change's transaction and
registers a ``transaction.on_commit`` callback, so a rolled back change
queues nothing. An action that makes several changes runs inside
``one_notice()``, and then sends one email that lists them all.

The callback reads the Account again and writes to its login address as it
is then. It sends nothing to a missing or inactive Account, or to an address
the Account has not verified (ADR 0081): staff can mistype a new login
address while the player's sessions stay signed in, so a signed-in session
does not show that the address is the player's. A password reset is the
one exception, with everything it changed: its key was mailed to that
address.

The email names what changed, when, in UTC to the minute, and OPEN's
security contact as plain text. It holds no link, secret, code, IP address,
user agent, request host, email address, provider uid, or passkey name.
"""

import logging
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any

from allauth.account.models import EmailAddress
from allauth.socialaccount.providers import registry
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Value
from django.db.models.functions import Lower
from django.utils import timezone

from apps.accounts.email_change import security_contact
from apps.accounts.sign_in_methods import SignInMethodChange
from apps.emails.rendering import render_email, utc_minute
from apps.emails.services import queue_email

logger = logging.getLogger(__name__)

SIGN_IN_CHANGED = "accounts/email/sign_in_changed"


@dataclass(frozen=True)
class Change:
    """One ``sign_in_method_changed``, without its Account."""

    change: SignInMethodChange
    provider: str = ""
    by_staff: bool = False


@dataclass(frozen=True)
class _Noted:
    account_id: int
    change: Change
    at: datetime


# The changes ``one_notice()`` collects, or None outside it.
_collecting: ContextVar[list[_Noted] | None] = ContextVar(
    "sign_in_notice_collecting", default=None
)


@contextmanager
def one_notice() -> Iterator[None]:
    """Send one email per Account for every change made inside.

    Enter it inside the changes' ``transaction.atomic()``. Each change is
    added to the email by its own on_commit callback, so Django drops the
    ones a savepoint rolled back. An exception registers no email.
    """
    committed: list[_Noted] = []
    token = _collecting.set(committed)
    try:
        yield
    finally:
        _collecting.reset(token)
    # Runs after the callbacks that fill ``committed``.
    transaction.on_commit(partial(_send_each, committed))


def note_change(
    sender: object,
    *,
    account_id: int,
    change: SignInMethodChange,
    provider: str,
    by_staff: bool,
    **kwargs: Any,
) -> None:
    """``sign_in_method_changed`` receiver: email the player on commit."""
    noted = _Noted(account_id, Change(change, provider, by_staff), timezone.now())
    collecting = _collecting.get()
    if collecting is None:
        transaction.on_commit(partial(_send_each, [noted]))
    else:
        transaction.on_commit(partial(collecting.append, noted))


def _send_each(committed: list[_Noted]) -> None:
    """One email to each Account, in the order of its first change."""
    by_account: dict[int, list[_Noted]] = {}
    for noted in committed:
        by_account.setdefault(noted.account_id, []).append(noted)
    for account_id, notes in by_account.items():
        send_sign_in_notice(account_id, [n.change for n in notes], notes[0].at)


def send_sign_in_notice(
    account_id: int, changes: Sequence[Change], at: datetime
) -> None:
    """Queue the email about ``changes`` (in an on_commit callback of them).

    A failure is logged with the error class only and never fails the
    change, which has already committed.
    """
    try:
        account = get_user_model()._default_manager.filter(pk=account_id).first()
        if account is None or not account.is_active:
            return
        address = str(account.email)
        # A reset's key was mailed to this address.
        reset = any(c.change is SignInMethodChange.PASSWORD_RESET for c in changes)
        if not reset and not _is_verified(account_id, address):
            return
        queue_email(
            render_sign_in_notice(address, changes, at=at), template=SIGN_IN_CHANGED
        )
    except Exception as error:
        logger.error(
            "Could not queue a sign-in change notice (%s).", type(error).__name__
        )


def _is_verified(account_id: int, address: str) -> bool:
    """Whether the Account verified this address, in any case."""
    rows = EmailAddress.objects.filter(user_id=account_id, verified=True)
    verified: bool = (
        rows.alias(email_lower=Lower("email"))
        .filter(email_lower=Lower(Value(address)))
        .exists()
    )
    return verified


def render_sign_in_notice(
    address: str, changes: Sequence[Change], *, at: datetime
) -> EmailMultiAlternatives:
    """The email to ``address`` about ``changes``."""
    return render_email(
        SIGN_IN_CHANGED,
        address,
        {
            "changes": _sentences(changes),
            "changed_at": utc_minute(at),
            "contact": security_contact(),
            "by_staff": any(change.by_staff for change in changes),
        },
    )


def _sentences(changes: Sequence[Change]) -> list[str]:
    """One sentence per kind of change, in the enum's order."""
    order = list(SignInMethodChange)
    counts = Counter(changes)
    return [
        _sentence(change, counts[change])
        for change in sorted(counts, key=lambda change: order.index(change.change))
    ]


def _provider_name(provider: str) -> str:
    """The provider's name, such as Google, never anything of the account."""
    provider_class = registry.get_class(provider)
    return str(provider_class.name) if provider_class else provider.capitalize()


def _sentence(change: Change, count: int) -> str:
    """What one kind of change did, ``count`` times."""
    staff = change.by_staff
    match change.change:
        case SignInMethodChange.PASSWORD_CHANGED:
            if staff:
                return "OPEN staff set a new password for your account."
            return "Your password was changed."
        case SignInMethodChange.PASSWORD_SET:
            return "A password was added to your account."
        case SignInMethodChange.PASSWORD_RESET:
            return "Your password was reset."
        case SignInMethodChange.PASSWORD_TURNED_OFF:
            if staff:
                return "OPEN staff turned off your password."
            return "Your password was turned off."
        case SignInMethodChange.TOTP_ADDED:
            return "An authenticator app was added."
        case SignInMethodChange.TOTP_REMOVED:
            if staff:
                return "OPEN staff removed your authenticator app."
            return "Your authenticator app was removed."
        case SignInMethodChange.PASSKEY_ADDED:
            return "A passkey was added."
        case SignInMethodChange.PASSKEY_REMOVED:
            if staff:
                passkeys = "a passkey" if count == 1 else f"{count} passkeys"
                return f"OPEN staff removed {passkeys} from your account."
            if count == 1:
                return "A passkey was removed."
            return f"{count} passkeys were removed."
        case SignInMethodChange.RECOVERY_CODES_MADE:
            return "New recovery codes were made. The old ones no longer work."
        case SignInMethodChange.PROVIDER_CONNECTED:
            name = _provider_name(change.provider)
            return (
                f"A {name} account was connected. "
                "It can now sign in to your OPEN account."
            )
        case SignInMethodChange.PROVIDER_DISCONNECTED:
            name = _provider_name(change.provider)
            if count == 1:
                return f"A {name} account was disconnected."
            return f"{count} {name} accounts were disconnected."
