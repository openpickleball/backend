"""One signal for every change to how an Account signs in (#976, ADR 0182).

``sign_in_method_changed`` tells that a password, a two-factor method, a
passkey, the recovery codes, or a connected provider account changed. It
is sent inside the change's own ``transaction.atomic()``, under the
Account's lock, with ``send()``: a receiver that raises fails the change
with it, and a receiver that writes commits with it. A receiver that must
wait for the commit uses ``transaction.on_commit``, as
``apps.accounts.sign_in_notice`` does for the email.

Most changes come from allauth's signals. OPEN reports the others itself
with ``report_sign_in_change``:

- A new authenticator app and new recovery codes
  (``apps.accounts.mfa_views``): allauth sends those signals after the
  commit, so ``report_authenticator_added`` ignores them.
- The passkeys and provider accounts a password reset removes, and the
  methods removed at the console (``apps.accounts.passkeys``,
  ``apps.accounts.social_adapter``): allauth has no part in them.
- Passwords set in the admin (``config.admin``, ``apps.accounts.admin``).

Recovery codes made with a first method, or removed with the last one, are
part of that change and are not reported. Nor is a provider sign-up, which
is a new Account, or Account deletion, which ends the Account. A password
set with ``manage.py changepassword`` is not reported either: Django's
command has no hook.
"""

from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast

from allauth.core import ratelimit
from allauth.mfa.models import Authenticator
from django.dispatch import Signal

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse


class SignInMethodChange(StrEnum):
    """What changed, in the order an email lists them."""

    PASSWORD_CHANGED = "password_changed"  # noqa: S105 - a change, not a password
    PASSWORD_SET = "password_set"  # noqa: S105 - a change, not a password
    PASSWORD_RESET = "password_reset"  # noqa: S105 - a change, not a password
    PASSWORD_TURNED_OFF = "password_turned_off"  # noqa: S105 - a change, not a password
    TOTP_ADDED = "totp_added"
    TOTP_REMOVED = "totp_removed"
    PASSKEY_ADDED = "passkey_added"
    PASSKEY_REMOVED = "passkey_removed"
    RECOVERY_CODES_MADE = "recovery_codes_made"
    PROVIDER_CONNECTED = "provider_connected"
    PROVIDER_DISCONNECTED = "provider_disconnected"


# Arguments: account_id (int), change (SignInMethodChange), provider (str, the
# provider's id, empty unless a provider account changed), and by_staff (bool,
# True when OPEN staff made the change to another person's Account, or at the
# console). The sender is SignInMethodChange.
sign_in_method_changed = Signal()

_REMOVED = {
    Authenticator.Type.TOTP.value: SignInMethodChange.TOTP_REMOVED,
    Authenticator.Type.WEBAUTHN.value: SignInMethodChange.PASSKEY_REMOVED,
}


def report_sign_in_change(
    account_id: int,
    change: SignInMethodChange,
    *,
    provider: str = "",
    by_staff: bool = False,
) -> None:
    """Send ``sign_in_method_changed``. Call it inside the change's
    ``transaction.atomic()``, under the Account's lock."""
    sign_in_method_changed.send(
        sender=SignInMethodChange,
        account_id=account_id,
        change=change,
        provider=provider,
        by_staff=by_staff,
    )


def over_change_limit(
    request: "HttpRequest", *, adds: bool = False
) -> "HttpResponse | None":
    """Count one change of a sign-in method, or return allauth's 429.

    Each change sends an email, so the changes have hourly limits in
    ``ACCOUNT_RATE_LIMITS``. What ``adds`` (an authenticator app, a passkey,
    or new recovery codes) counts for the whole Account
    (``add_sign_in_method``). Every change also counts in its own session
    (``change_sign_in_method``), and a removal counts only there:
    another session can never use up the player's removals. Someone who copied
    the player's own session shares its count, and signing in again starts a
    new one. Removals need no limit for the Account, since each needs a method
    that was added.

    The Account's limit comes first, so an addition it refuses takes nothing
    from the session's. allauth hashes the session's key before it goes into
    the cache. Call this once per request that will make a change, after
    every check that may refuse it and before anything is written. The count
    is in the cache, outside the transaction, so a change that fails later
    still counts.
    """
    limited = None
    if adds:
        limited = ratelimit.consume_or_429(request, action="add_sign_in_method")
    if limited is None:
        limited = ratelimit.consume_or_429(
            request, action="change_sign_in_method", key=request.session.session_key
        )
    return cast("HttpResponse | None", limited)


def report_method_removed(
    account_id: int, kind: str, *, by_staff: bool = False
) -> None:
    """Report a removed authenticator of this type. Recovery codes go with
    the last method, so they are not a change of their own."""
    change = _REMOVED.get(kind)
    if change is not None:
        report_sign_in_change(account_id, change, by_staff=by_staff)


def report_password_changed(sender: object, user: Any, **kwargs: Any) -> None:
    """allauth's ``password_changed`` receiver."""
    report_sign_in_change(user.pk, SignInMethodChange.PASSWORD_CHANGED)


def report_password_set(sender: object, user: Any, **kwargs: Any) -> None:
    """allauth's ``password_set`` receiver: a first password."""
    report_sign_in_change(user.pk, SignInMethodChange.PASSWORD_SET)


def report_password_reset(sender: object, user: Any, **kwargs: Any) -> None:
    """allauth's ``password_reset`` receiver."""
    report_sign_in_change(user.pk, SignInMethodChange.PASSWORD_RESET)


def report_authenticator_added(
    sender: object, user: Any, authenticator: Authenticator, **kwargs: Any
) -> None:
    """allauth's ``authenticator_added`` receiver, for a passkey only. The
    others arrive after the commit: OPEN's views report those."""
    if authenticator.type == Authenticator.Type.WEBAUTHN:
        report_sign_in_change(user.pk, SignInMethodChange.PASSKEY_ADDED)


def report_authenticator_removed(
    sender: object, user: Any, authenticator: Authenticator, **kwargs: Any
) -> None:
    """allauth's ``authenticator_removed`` receiver."""
    report_method_removed(user.pk, authenticator.type)


def report_provider_connected(sender: object, sociallogin: Any, **kwargs: Any) -> None:
    """allauth's ``social_account_added`` receiver. A sign-up through a
    provider does not send it."""
    report_sign_in_change(
        sociallogin.user.pk,
        SignInMethodChange.PROVIDER_CONNECTED,
        provider=sociallogin.account.provider,
    )


def report_provider_disconnected(
    sender: object, socialaccount: Any, **kwargs: Any
) -> None:
    """allauth's ``social_account_removed`` receiver."""
    report_sign_in_change(
        socialaccount.user_id,
        SignInMethodChange.PROVIDER_DISCONNECTED,
        provider=socialaccount.provider,
    )


def connect_receivers() -> None:
    """Connect the receivers above, once (``AccountsConfig.ready``)."""
    from allauth.account import signals as account_signals
    from allauth.mfa import signals as mfa_signals
    from allauth.socialaccount import signals as social_signals

    for signal, receiver in (
        (account_signals.password_changed, report_password_changed),
        (account_signals.password_set, report_password_set),
        (account_signals.password_reset, report_password_reset),
        (mfa_signals.authenticator_added, report_authenticator_added),
        (mfa_signals.authenticator_removed, report_authenticator_removed),
        (social_signals.social_account_added, report_provider_connected),
        (social_signals.social_account_removed, report_provider_disconnected),
    ):
        signal.connect(receiver, dispatch_uid=f"apps.accounts.{receiver.__name__}")
