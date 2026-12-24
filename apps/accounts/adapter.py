"""OPEN's django-allauth account adapter (``ACCOUNT_ADAPTER``)."""

import ipaddress
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core import context as allauth_context
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.sites.shortcuts import get_current_site
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpRequest

from apps.accounts.deletion import PLACEHOLDER_EMAIL_MESSAGE, is_deleted_email
from apps.accounts.devices import note_sign_in
from apps.accounts.sessions import start_lifetime
from apps.accounts.validators import (
    is_canonical_email,
    is_encodable_password,
    normalize_email_address,
    normalized_email_errors,
)
from apps.emails.services import queue_email
from apps.players.signup import (
    create_player_from_hold,
    drop_signup_details,
    is_signup_refused,
    refuse_signup,
)
from config.throttling import client_ip

# The client IP allauth stores and counts when the request carries none:
# every such request shares it, as the API throttles share one bucket.
FALLBACK_CLIENT_IP = "0.0.0.0"  # noqa: S104 - a stored placeholder, nothing binds it
# Hashed in place of a password that is not UTF-8 text, so the refusal
# takes as long as a wrong password.
_TIMING_PASSWORD = "not-a-password-timing-stand-in"  # noqa: S105 - hashed only to take time, opens no account

_ALLAUTH_MFA_STAGE = "allauth.mfa.stages.AuthenticateStage"
_MFA_STAGE = "apps.accounts.stages.AuthenticateStage"

if TYPE_CHECKING:
    from allauth.account.models import EmailAddress
    from django.contrib.auth.models import _User


class AccountAdapter(DefaultAccountAdapter):
    """allauth's account adapter, with OPEN's email rules (ADR 0003)."""

    def logout(self, request: HttpRequest) -> None:
        """allauth's logout, which flushes the session, keeping a signup
        refusal (issue #114).

        Without this, a refused session could log out and sign up again
        with another age. Only the flag carries over, nothing else.
        """
        refused = is_signup_refused(request.session)
        super().logout(request)
        if refused:
            refuse_signup(request.session)

    def login(self, request: HttpRequest, user: AbstractBaseUser) -> None:
        """allauth's login, which runs once every login stage passed, then
        the session's lifetime clocks and the new device check (#100, ADR
        0047). Django's login sets ``last_login``, so it is read first."""
        signed_in_before = user.last_login is not None
        super().login(request, user)
        start_lifetime(request.session)
        note_sign_in(request, cast("_User", user), signed_in_before)

    def get_login_stages(self) -> list[str]:
        """allauth's login stages, with OPEN's MFA stage in place of its
        own (#801)."""
        return [
            _MFA_STAGE if stage == _ALLAUTH_MFA_STAGE else stage
            for stage in super().get_login_stages()
        ]

    def is_safe_url(self, url: object) -> bool:
        """Whether allauth may send the browser to ``url`` (#176, ADR 0151).

        allauth asks this for the ``callback_url`` of the social login
        redirect form, where the browser lands after the provider. Only a
        path on the same origin (starting with one ``/``) or a URL on
        ``FRONTEND_URL``'s exact origin is safe; anything else, including
        a URL with user info, a backslash, whitespace, or a control
        character, is refused. The request's host is never consulted.
        """
        if not isinstance(url, str) or not url:
            return False
        if "\\" in url or any(char.isspace() or ord(char) < 32 for char in url):
            return False
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        if not parts.scheme and not parts.netloc:
            return url.startswith("/") and not url.startswith("//")
        frontend = urlsplit(settings.FRONTEND_URL)
        return (parts.scheme, parts.netloc) == (frontend.scheme, frontend.netloc)

    def get_client_ip(self, request: HttpRequest) -> str:
        """OPEN's client IP, for allauth's rate limits and user sessions.

        Only the ``CLIENT_IP_HEADER`` value, parsed by the API throttles'
        ``client_ip`` (ADR 0030): never ``X-Forwarded-For``,
        ``Forwarded``, or ``REMOTE_ADDR``. An IPv6 address is its /64
        network address, an IPv4-mapped one its IPv4 address. A missing
        or invalid value is ``FALLBACK_CLIENT_IP``, so allauth never
        refuses a request for want of an address (#100).
        """
        address = client_ip(request)
        if address is None:
            return FALLBACK_CLIENT_IP
        if isinstance(address, ipaddress.IPv6Network):
            return str(address.network_address)
        return str(address)

    def clean_email(self, email: str) -> str:
        """Normalize an address, then apply the Account email rules to it.

        allauth calls this for a new address: at sign-up, and when an
        Account adds an address (with ACCOUNT_CHANGE_EMAIL, how it changes
        its address). Login and the password reset request never call it:
        they check the address with is_canonical_email instead (here in
        authenticate, and in OPEN's RequestPasswordResetInput in
        headless_views.py). The address is normalized like the manager does
        (NFKC, strip, lowercase per character), then checked for ASCII,
        length, and format, in that order. The error carries the rule's
        fixed message, never the submitted value. A deleted Account's
        placeholder address is refused too (#344).
        """
        normalized = normalize_email_address(email)
        errors = normalized_email_errors(normalized)
        if errors:
            raise errors[0]
        if is_deleted_email(normalized):
            # Only a deletion writes a placeholder address (#344): an
            # Account with one that is inactive counts as deleted.
            raise ValidationError(PLACEHOLDER_EMAIL_MESSAGE, code="invalid")
        cleaned: str = super().clean_email(normalized)
        return cleaned

    def authenticate(
        self, request: HttpRequest, **credentials: Any
    ) -> AbstractBaseUser | None:
        """Refuse a non-canonical address before any backend sees it.

        Both backends normalize the address and so would find the Account
        for a variant that NFKC folds onto its address (U+017F long s, or
        fullwidth letters). allauth would then treat the variant as a new,
        unverified address of that Account. A variant is no Account's login
        (ADR 0003), so it fails like a wrong password: the login rate limit
        is still consumed, the password is still hashed (the same time as a
        miss), and no backend runs. A password that is not UTF-8 text fails
        the same way, with a fixed stand-in hashed instead (#100).
        """
        email = credentials.get("email")
        password = credentials.get("password")
        if (isinstance(email, str) and not is_canonical_email(email)) or (
            password is not None and not is_encodable_password(password)
        ):
            # A password that is not UTF-8 text cannot be hashed: it fails
            # like a wrong one, timed with a fixed stand-in (#100).
            if not is_encodable_password(password):
                credentials = {**credentials, "password": _TIMING_PASSWORD}
            self.pre_authenticate(request, **credentials)
            get_user_model()().set_password(credentials.get("password"))
            self.authentication_failed(request, **credentials)
            return None
        user: AbstractBaseUser | None = super().authenticate(request, **credentials)
        return user

    def _get_login_attempts_cache_key(
        self, request: HttpRequest, **credentials: Any
    ) -> str:
        """The failed login counter's key: the submitted address alone.

        allauth prefixes the current site's domain, which, with no sites
        app, is the Host header as sent. An allowed host with another
        port or letter case passes Django's host check, so each spelling
        would start a fresh counter (#100). allauth's password reset
        clears the counter through this same key.
        """
        login = credentials.get("email", credentials.get("username", ""))
        return f"login:{str(login).lower()}"

    def send_mail(
        self, template_prefix: str, email: str, context: dict[str, Any]
    ) -> None:
        """Queue every allauth email instead of sending it in the request.

        The message is rendered here with allauth's own context (the
        request, the address, the current site, then the flow's context),
        as allauth's send_mail does, and stored by ``queue_email``. A task
        on the email queue sends it after the transaction commits, so the
        request never waits on the provider, and the address and any key
        stay out of the task's arguments (ADR 0016).
        """
        request = allauth_context.request
        ctx: dict[str, Any] = {
            "request": request,
            "email": email,
            "current_site": get_current_site(request),
        }
        ctx.update(context)
        message = self.render_mail(template_prefix, email, ctx)
        queue_email(message, template=template_prefix)

    def send_password_reset_mail(
        self, user: AbstractBaseUser, email: str, context: dict[str, Any]
    ) -> None:
        """Mail the reset key to the Account's stored address only.

        allauth passes the submitted spelling as ``email``. A key goes to
        ``User.email``, never to that spelling, and a submitted address that
        is not canonical gets nothing, like an unknown address (the answer is
        the same either way).
        """
        if not is_canonical_email(email):
            return
        stored = getattr(user, get_user_model().EMAIL_FIELD)
        self.send_mail("account/email/password_reset_key", stored, context)

    def confirm_email(
        self, request: HttpRequest, email_address: "EmailAddress"
    ) -> bool:
        """Verify an address in one transaction.

        Verifying with ACCOUNT_CHANGE_EMAIL changes several rows: the old
        primary EmailAddress, the new one, the Account's User.email, and
        then removes the other addresses. If any write fails (the database
        refuses a User.email that another Account took meanwhile), all of
        them roll back, so User.email and the EmailAddress rows never split.

        Verifying the login address also creates the Account's Player from
        the details stored at signup, in the same transaction (#476, ADR
        0094). A create that fails keeps the details and never fails the
        verification.
        """
        with transaction.atomic():
            # The Account first, as Account deletion and create_player lock
            # it, so the address rows never wait ahead of it.
            list(
                get_user_model()
                ._default_manager.select_for_update()
                .filter(pk=email_address.user_id)
                .values_list("pk", flat=True)
            )
            confirmed: bool = super().confirm_email(request, email_address)
            if confirmed:
                player = create_player_from_hold(email_address)
                if player is not None:
                    # The session's plain-text copy must not outlive the
                    # Player (ADR 0017).
                    drop_signup_details(request.session, player.account)
        return confirmed
