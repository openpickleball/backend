"""OPEN's django-allauth social account adapter (``SOCIALACCOUNT_ADAPTER``,
#176, ADR 0151).

Social login is identity linking (hard rule 8). A provider login never
creates an Account by itself and never signs in to an Account by its
address: only a provider account already connected to an Account signs
in to it. OPEN keeps nothing of the provider's profile.
"""

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from allauth.account.authentication import get_authentication_records
from allauth.account.models import EmailAddress
from allauth.account.utils import user_email
from allauth.headless.constants import Client
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.base.constants import AuthProcess
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction

from apps.accounts.sessions import signed_in_account
from apps.accounts.sign_in_methods import SignInMethodChange, report_sign_in_change
from apps.accounts.validators import normalize_email_address
from apps.audit.models import AuditAction
from apps.audit.services import record_event

if TYPE_CHECKING:
    from allauth.socialaccount.models import SocialLogin
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.http import HttpRequest


def on_frontend_origin(url: str) -> str:
    """``url`` with its scheme and host replaced by ``FRONTEND_URL``'s.

    The provider callbacks are served on the web app's origin, which routes
    ``/_allauth/`` to the API (ADR 0063), so the browser keeps its session
    cookie. The request's Host header never chooses the callback URL a
    provider is sent.
    """
    frontend = urlsplit(settings.FRONTEND_URL)
    parts = urlsplit(url)
    return urlunsplit((frontend.scheme, frontend.netloc, parts.path, parts.query, ""))


def frontend_callback_url(
    original: "Callable[..., str]",
) -> "Callable[..., str]":
    """allauth's ``get_callback_url``, moved onto the web app's origin."""

    def get_callback_url(self: Any, request: "HttpRequest", app: Any) -> str:
        return on_frontend_origin(original(self, request, app))

    get_callback_url.__wrapped__ = original  # type: ignore[attr-defined]
    return get_callback_url


def install_frontend_callback_urls() -> None:
    """Build every OAuth 2 and OpenID Connect callback URL from
    ``FRONTEND_URL`` (``AccountsConfig.ready``).

    allauth builds the URL in each provider's OAuth 2 adapter, from the
    request's host, with no adapter hook. This covers the providers whose
    views use ``OAuth2Adapter.get_callback_url`` or
    ``OpenIDConnectOAuth2Adapter.get_callback_url`` (Google and Facebook
    do). Not every provider allauth ships does: some override the method
    or build the URL elsewhere (OAuth 1 and OpenID providers among them),
    so a provider issue must check its own provider. allauth's own method
    still reverses the path, so only the origin changes.
    """
    from allauth.socialaccount.providers.oauth2.views import OAuth2Adapter
    from allauth.socialaccount.providers.openid_connect.views import (
        OpenIDConnectOAuth2Adapter,
    )

    for adapter_class in (OAuth2Adapter, OpenIDConnectOAuth2Adapter):
        method = adapter_class.__dict__["get_callback_url"]
        if not hasattr(method, "__wrapped__"):
            adapter_class.get_callback_url = frontend_callback_url(method)


def clear_extra_data(sender: object, instance: Any, **kwargs: Any) -> None:
    """Store every provider account with empty ``extra_data``.

    A ``pre_save`` receiver on ``SocialAccount``: allauth writes the
    provider's profile into ``extra_data`` at signup and connect and again
    on every later login (``SocialLogin.lookup`` saves it before any
    adapter hook runs), so only a receiver catches every save. OPEN keeps
    nothing of it (decision 4, ADR 0151).
    """
    instance.extra_data = {}


def lock_before_update(sender: object, instance: Any, **kwargs: Any) -> None:
    """Lock the Account, then the provider account, before an existing
    provider account is saved, and refuse a row gone or moved meanwhile.

    A ``pre_save`` receiver on ``SocialAccount``. allauth's
    ``SocialLogin._lookup_by_socialaccount`` reads the row without a lock
    and updates it on every login. It never inserts a row deleted in
    between (``safe_save``, since 65.23), but another save of the row
    could (Django inserts when its UPDATE matches nothing), and it does
    not see a row that moved to another Account. Without this, the save
    would also lock the row before the Account, the reverse of a reset, a
    disconnect, and Account deletion. So the save needs a transaction
    (``apps.accounts.social_callback`` gives the login one), locks the
    Account row first, as they do, then the row, and raises
    ``PermissionDenied`` (allauth's headless callback answers
    ``error=permission_denied``) when the row is gone or another
    Account's. A new row (a signup or a connect) is not checked here.
    """
    from allauth.socialaccount.models import SocialAccount

    if instance._state.adding:
        return
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "Save an existing provider account inside a transaction, so its "
            "Account and row are locked until the save commits."
        )
    lock_account(instance.user_id)
    stored = (
        SocialAccount.objects.select_for_update()
        .filter(pk=instance.pk)
        .values_list("user_id", flat=True)
        .first()
    )
    if stored is None or stored != instance.user_id:
        raise PermissionDenied


def lock_accounts(pks: Iterable[int]) -> None:
    """Take these Account rows ``FOR NO KEY UPDATE``, in primary key order.

    Two of these locks exclude each other, and each excludes the ``FOR
    UPDATE`` of Account deletion and the MFA views and every change of the
    Account, so a connect, a disconnect, a password reset, and a deletion
    never interleave. ``FOR UPDATE`` would also exclude the ``FOR KEY
    SHARE`` that an Audit Event's foreign key takes at commit: a request
    that deleted a session row would then wait for the Account while a
    callback that holds the Account waits for that row (#177). The MFA views
    and a password reset (``remove_passkeys_after_reset``) do take ``FOR
    UPDATE`` before they end sessions, so ending a session from the session
    list, a password change (#859), and setting a password in the admin,
    take this lock first too (#833). Every change of a password then takes
    ``FOR UPDATE`` as well, when its signal ends the access of AI assistants
    (``apps.partners.linked_apps.end_assistant_access``, #944): a caller that
    sends it should hold no row that a transaction holding the Account ``FOR
    KEY SHARE`` may wait for. That module lists the rare cycles left.
    """
    list(
        get_user_model()
        ._default_manager.select_for_update(no_key=True)
        .filter(pk__in=set(pks))
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def lock_account(pk: int) -> None:
    """Take one Account row's lock (``lock_accounts``)."""
    lock_accounts([pk])


# The unique constraint allauth's migration puts on (provider, uid).
_PROVIDER_UID_CONSTRAINT = "socialaccount_socialaccount_provider_uid_"


def is_provider_uid_conflict(error: IntegrityError) -> bool:
    """Whether ``error`` is the (provider, uid) unique constraint's."""
    diag = getattr(error.__cause__, "diag", None)
    name = getattr(diag, "constraint_name", None) or ""
    return name.startswith(_PROVIDER_UID_CONSTRAINT)


def record_social_change(action: AuditAction, account: Any, social: Any) -> None:
    """One ``social.*`` event: the Account as actor and target, and the
    provider id only, never the provider's uid or an address."""
    record_event(
        action=action,
        target=account,
        actor=account,
        after={"provider": social.provider},
    )


def record_connect(
    sender: object, request: Any, sociallogin: Any, **kwargs: Any
) -> None:
    """``social_account_added`` receiver: record a connect in its own
    transaction (``apps.accounts.social_callback``)."""
    record_social_change(
        AuditAction.SOCIAL_CONNECT, sociallogin.user, sociallogin.account
    )


def provider_proven_by_session(
    request: Any, account: Any, *, client: Client | None
) -> tuple[str, str] | None:
    """The provider account, as ``(provider, uid)``, that a password reset
    from a key keeps, or None to keep none (#768, ADR 0151).

    Call in the reset's transaction, before the password is set: the
    Account row is locked, then everything is read fresh, since
    ``request.user`` was loaded before the lock. There is
    one only when the Account has no usable password yet, and the browser
    that resets is signed in to this Account through that provider
    account (allauth's own record in the session). The app client never
    has one.

    Having had no password is not enough: someone can sign up with their
    own provider account and another person's address, and the mailbox
    owner's reset must lock them out. Only the last sign-in the session
    records counts, second factors aside, and only when it is a provider
    login. An earlier one never does: a provider login abandoned at the
    second factor leaves its record, and the player can then sign in with
    a passkey, or through another provider account, in the same session.
    """
    lock_account(account.pk)
    if client != Client.BROWSER:
        return None
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or user.pk != account.pk:
        return None
    if signed_in_account(request, account.pk) is None:
        return None
    stored = get_user_model()._default_manager.filter(pk=account.pk).first()
    if stored is None or stored.has_usable_password():
        return None
    sign_ins = [
        record
        for record in get_authentication_records(request, stored)
        # Not a second factor or a reauthentication with one, which follow
        # a sign-in. A passkey sign-in is recorded as passwordless.
        if record.get("method") != "mfa" or record.get("passwordless")
    ]
    if not sign_ins or sign_ins[-1].get("method") != "socialaccount":
        return None
    provider, uid = sign_ins[-1].get("provider"), sign_ins[-1].get("uid")
    if not (isinstance(provider, str) and provider and isinstance(uid, str) and uid):
        return None
    return provider, uid


def disconnect_providers_after_reset(
    account: Any, *, keep: tuple[str, str] | None
) -> None:
    """Disconnect the provider accounts of ``account`` in a password reset
    from a key (decision 3, ADR 0151), recording one ``social.disconnect``
    event and sending one ``sign_in_method_changed`` (#976) per provider
    account before its delete. Call it before allauth's
    own reset, which deletes some of them with no event (#974).

    Someone who knew the password could have connected their own provider
    account, which signs in alone; the mailbox owner's reset locks them
    out, as it does a planted passkey (ADR 0056). ``keep`` is what
    ``provider_proven_by_session`` returned before the password was set:
    that one provider account stays as it is, with no event, if it is
    still connected to the Account (#768). Call inside the reset's
    transaction: the Account row is locked first, then each provider
    account.
    """
    from allauth.socialaccount.models import SocialAccount

    lock_account(account.pk)
    for social in (
        SocialAccount.objects.select_for_update()
        .filter(user_id=account.pk)
        .order_by("pk")
    ):
        if (social.provider, social.uid) == keep:
            continue
        record_social_change(AuditAction.SOCIAL_DISCONNECT, account, social)
        report_sign_in_change(
            account.pk,
            SignInMethodChange.PROVIDER_DISCONNECTED,
            provider=social.provider,
        )
        social.delete()


class ProviderNotConfigured(SocialApp.DoesNotExist, ValueError):
    """No provider in the settings answers to a provider id and client id.

    Both kinds, since allauth catches one or the other: the redirect form
    turns ``ObjectDoesNotExist`` into ``unknown_provider``, and
    ``get_pending_signup`` reads only a ``ValueError`` as no pending signup.
    """


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    """allauth's social account adapter, with OPEN's rules."""

    def get_provider(
        self, request: "HttpRequest", provider: str, client_id: str | None = None
    ) -> Any:
        """allauth's provider lookup, raising ``ProviderNotConfigured`` when
        the settings hold no such provider.

        A session can hold a pending signup from a provider turned off
        since, or from its old client id. With allauth's own error, every
        ``auth/session`` answer of that session would be a 500 (#177).
        """
        try:
            return super().get_provider(request, provider, client_id=client_id)
        except SocialApp.DoesNotExist as error:
            raise ProviderNotConfigured from error

    def serialize_instance(self, instance: Any) -> dict[str, Any]:
        """allauth's copy for the session, without an Account's password
        hash or a player's names (#177).

        A login that waits keeps the whole Account there, and nothing
        needs the hash. The names are no Account fields: allauth sets them
        from the signup form. The signup details hold them instead, and
        are dropped once the Player exists; this copy would not be.
        """
        data: dict[str, Any] = super().serialize_instance(instance)
        if isinstance(instance, get_user_model()):
            for name in ("password", "first_name", "last_name"):
                data.pop(name, None)
        return data

    def deserialize_instance(self, model: Any, data: Any) -> Any:
        """allauth's instance from that copy. A stored Account's password
        is deferred, so it is read from the database when needed and a save
        never writes an empty one."""
        instance = super().deserialize_instance(model, data)
        if (
            isinstance(instance, get_user_model())
            and instance.pk is not None
            and "password" not in data
        ):
            del instance.__dict__["password"]
        return instance

    def is_auto_signup_allowed(
        self, request: "HttpRequest", sociallogin: "SocialLogin"
    ) -> bool:
        """Never: a new player always finishes OPEN's provider signup (the
        age screen, the signup details, and the agreements)."""
        return False

    def can_authenticate_by_email(self, login: "SocialLogin", email: str) -> bool:
        """Never, whatever a provider's ``EMAIL_AUTHENTICATION`` setting or
        an app's ``email_authentication`` says.

        A provider login signs in only to the Account its provider account
        is connected to (ADR 0151). allauth's sign in by email matches any
        EmailAddress row, not ``get_by_natural_key``, and wipes the
        password. A provider issue that wants it must replace this and
        ``authenticate_by_email`` with OPEN's own lookup and record why in
        an ADR.
        """
        return False

    def authenticate_by_email(
        self, sociallogin: "SocialLogin"
    ) -> "tuple[AbstractBaseUser, str] | None":
        """Never an Account: see ``can_authenticate_by_email``. A provider
        issue that wants sign in by email replaces both, with an ADR."""
        return None

    def populate_user(
        self, request: "HttpRequest", sociallogin: "SocialLogin", data: Any
    ) -> "AbstractBaseUser":
        """Only the provider's address, as the signup form's suggestion.

        allauth copies the provider's username and names onto the user; no
        Player field, and no Account field but the address, ever comes from
        the provider.
        """
        user: AbstractBaseUser = sociallogin.user
        email = data.get("email")
        user_email(user, email if isinstance(email, str) else "")
        return user

    def pre_social_login(
        self, request: "HttpRequest", sociallogin: "SocialLogin"
    ) -> None:
        """Drop the provider's profile and token before the login is used or
        held in the session for a pending signup (decision 4).

        A connect locks the signed-in Account's row first, as Account
        deletion does, and then refuses an Account no longer active, a
        session no longer stored, or a session whose password hash no
        longer matches: a deletion or a password reset that committed
        after the request loaded its user still stops the connect.
        """
        sociallogin.account.extra_data = {}
        # Nor the provider's token: serialize() keeps it, so a pending
        # signup or a stashed connect would hold it in the session.
        sociallogin.token = None
        if sociallogin.state.get("process") != AuthProcess.CONNECT:
            return
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return
        lock_account(user.pk)
        if signed_in_account(request, user.pk) is None:
            raise PermissionDenied

    def save_user(
        self,
        request: "HttpRequest",
        sociallogin: "SocialLogin",
        form: Any = None,
    ) -> "AbstractBaseUser":
        """allauth's save of a new Account from provider signup, with one
        address only: the login the form holds.

        The address is verified only when it is, after normalization, an
        address the provider marked verified. The provider's other
        addresses are never stored, so allauth cannot make one of them the
        login. Auto signup is off, so there is always a form.
        """
        if form is None:
            raise ValueError("A provider signup always has a form.")
        login = form.cleaned_data["email"]
        verified = any(
            address.verified and normalize_email_address(address.email) == login
            for address in sociallogin.email_addresses
        )
        sociallogin.email_addresses = [
            EmailAddress(email=login, primary=True, verified=verified)
        ]
        user: AbstractBaseUser = super().save_user(request, sociallogin, form=form)
        if not EmailAddress.objects.filter(user=user).exists():
            # allauth skips an address another Account's pending change
            # still holds, as at email signup (SignupInput.save).
            EmailAddress.objects.create(
                user=user, email=login, primary=True, verified=verified
            )
        return user

    def get_connect_redirect_url(
        self, request: "HttpRequest", socialaccount: Any
    ) -> str:
        """allauth's fallback after a connect: the web app's provider page,
        since allauth's own connections page is not served."""
        url: str = settings.HEADLESS_FRONTEND_URLS["socialaccount_login_error"]
        return url
