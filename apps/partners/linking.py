"""Log in with OPEN's pending requests and consent (issues #75 and #76).

The authorize view (``apps.partners.views.AuthorizeView``) checks an
authorization request through oauthlib and, for a signed-in browser
session, stores it with ``create_link_request`` under an opaque handle
(``secrets.token_urlsafe(32)``, 43 characters). Only the handle's SHA-256
is stored (``LinkRequest.handle_hash``). The PWA's consent page reads it
and answers it through the consent API (``apps.partners.linking_api``),
which calls ``approve_link_request`` or ``deny_link_request``.

- A request lives ``OAUTH_LINK_REQUEST_SECONDS`` (600, fixed). An Account
  keeps at most ``MAX_LINK_REQUESTS_PER_ACCOUNT``: creating one deletes
  its expired ones and, past the limit, its oldest. It holds the Account
  (``hold_active_account``) before it deletes one, like an approval.
- Only the Account that started a request finds it (``live_link_request``);
  another Account's, an expired, an unknown, and a malformed handle are
  all the same ``LinkRequestNotFound``.
- Approval holds the Account (``hold_active_account``) before it locks the
  request row, the order Account deletion takes, and then holds the
  application row ``FOR SHARE`` and reads its ``linking_approved_at``
  again, so a suspension, revocation, or change of the linking approval
  (which lock it ``FOR UPDATE``) cannot land while it runs. Every Link
  Consent read and write inside the approval uses that fresh value; the
  view's precheck (``consent_covers``) does not, and is only a precheck. The Account must have a
  Player that may be shared with partners (``apps.players.sharing.
  shared_with_partners``: birth year and month present, Account active;
  a player aged 13 to 17 links like an adult, ADR 0123); otherwise
  ``LinkNotAllowed`` with fixed text that names no age, and the request
  stays so the player can deny it. The platform never learns why: a
  refused player denies, and the platform sees ``access_denied``.
  Then the row is deleted and oauthlib issues the code from the stored
  values only (its checks of the client, redirect URI, PKCE, and
  scopes run again), and one ``oauth_link.authorize`` Audit Event records
  it, only when oauthlib's answer added a code and no error: the Account
  as actor, the Player as target, the ``client_id``, the sorted scopes,
  and ``consent`` (``given`` or ``remembered``), nothing else. An
  application that changed so oauthlib refuses the request gets its
  error at the stored redirect URI; a redirect URI no longer registered
  as that exact string is never redirected to (``LinkRequestNotFound``,
  the row deleted).
- Approval on the consent page also writes the Account's Link Consent
  for the application (``LinkConsent``, #76, ADR 0116) in the same
  transaction, only when a code was issued and the request was made
  after the application's current linking approval (a consent page for
  a request made at or before it records nothing): the union of the scopes the player
  allowed since that approval, or a fresh record when the stored one was
  given before it. An AI assistant's is a fresh record each time, so its
  dates are the last time the player allowed it (#944). Suspension,
  revocation, and withdrawal of the linking
  approval delete the application's consents
  (``apps.partners.approval.delete_link_consents``), and the player
  removing the app deletes theirs (``apps.partners.linked_apps``, #77).
- A remembered consent (``consent_covers``: every requested scope stored,
  given after the current ``linking_approved_at``) lets the authorize step
  approve the request itself (``approve_remembered_link_request``). It is
  the same approval: the Account hold, the row lock, the application
  hold, the Player checks, oauthlib's issuance, and the Audit Event, with
  the coverage read again under the locks. It never writes the consent.
  An AI assistant's request (#943, ADR 0159) is never approved this way,
  whatever consent is stored: ``consent_covers`` and the approval each
  refuse it, so the player is asked every time.
  When the consent no longer covers the request or the Player may not
  link, it returns None and the request stays for the consent page. When
  oauthlib will not redirect at all (the client or the redirect URI is no
  longer valid), the row is already deleted and it returns None too, so
  the consent page then finds no request (404).
- Denial deletes the row and sends ``error=access_denied`` with the
  ``state``, never a description. No Audit Event, and a Link Consent is
  never changed.

Every answer that goes back to the client carries ``iss`` (RFC 9207), the
issuer django-oauth-toolkit puts on its own authorization responses. Its
parameters are appended to the registered redirect URI's own query,
which is kept exactly as registered.
"""

import hashlib
import re
import secrets
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.http import HttpRequest
from django.utils import timezone
from oauth2_provider.oauth2_backends import get_oauthlib_core
from oauth2_provider.settings import oauth2_settings
from oauthlib.oauth2.rfc6749.errors import (  # type: ignore[import-untyped]
    FatalClientError,
    OAuth2Error,
)

from apps.accounts.locks import hold_active_account
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.partners import assistant_connections
from apps.partners.models import (
    LINK_REQUEST_PKCE_METHOD,
    LinkConsent,
    LinkRequest,
    PartnerApplication,
)
from apps.players.models import Player
from apps.players.sharing import shared_with_partners

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

MAX_LINK_REQUESTS_PER_ACCOUNT: Final = 10
# secrets.token_urlsafe(32): 43 characters of the URL-safe base64 alphabet.
_HANDLE = re.compile(r"[A-Za-z0-9_-]{43}")
# An S256 challenge is the unpadded URL-safe base64 of a SHA-256: 43
# characters (RFC 7636).
_S256_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_STATE_LENGTH: Final = 500
# C0 controls and DEL; a NUL cannot be stored in Postgres text at all.
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

LINK_NOT_ALLOWED_NOT_SHARED: Final = (
    "This OPEN player profile cannot be linked to a partner app."
)
LINK_NOT_ALLOWED_NO_PLAYER: Final = (
    "Create your OPEN player profile before you link an account to a partner app."
)

# ``after.consent`` on an ``oauth_link.authorize`` Audit Event (#76).
CONSENT_GIVEN: Final = "given"
CONSENT_REMEMBERED: Final = "remembered"


class LinkRequestNotFound(Exception):
    """No live request of this Account has the handle. Fixed text; the
    API answers it with its one 404."""


class LinkNotAllowed(Exception):
    """The Account may not link (403 ``link_not_allowed``): no Player, or
    one that is not shared with partners. Fixed text, never an age."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def hash_handle(handle: str) -> str:
    """The stored form of a handle: its SHA-256, in hex."""
    return hashlib.sha256(handle.encode("ascii")).hexdigest()


def is_handle(value: str) -> bool:
    """Whether ``value`` has a handle's shape; anything else is never
    looked up."""
    return bool(_HANDLE.fullmatch(value))


def is_state(value: str | None) -> bool:
    """Whether ``value`` may be stored as a request's ``state``: none, or
    at most ``MAX_STATE_LENGTH`` characters with no control character."""
    return value is None or (
        len(value) <= MAX_STATE_LENGTH and not _CONTROL.search(value)
    )


def is_s256_challenge(value: str | None) -> bool:
    """Whether ``value`` has the shape of an S256 PKCE challenge."""
    return value is not None and bool(_S256_CHALLENGE.fullmatch(value))


def create_link_request(
    *,
    account: "_User",
    application: "PartnerApplication",
    redirect_uri: str,
    scopes: Sequence[str],
    state: str,
    code_challenge: str,
    resource: str = "",
) -> str:
    """Store a pending request for ``account`` and return its handle.
    ``resource`` is what an AI assistant named (#943), empty for a
    platform.

    The caller checked every value through oauthlib. Deletes the Account's
    expired requests and, past ``MAX_LINK_REQUESTS_PER_ACCOUNT``, its
    oldest live ones. Holds the Account first: every path that ends an
    app's access locks it ``FOR UPDATE`` before it deletes the same rows
    (#944).
    """
    handle = secrets.token_urlsafe(32)
    now = timezone.now()
    with transaction.atomic():
        # For the lock alone: an inactive Account's request can never be
        # approved.
        hold_active_account(account.pk)
        own = LinkRequest.objects.filter(account_id=account.pk)
        own.filter(expires_at__lte=now).delete()
        LinkRequest.objects.create(
            handle_hash=hash_handle(handle),
            account=account,
            application=application,
            redirect_uri=redirect_uri,
            scope=" ".join(scopes),
            resource=resource,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method=LINK_REQUEST_PKCE_METHOD,
            created_at=now,
            expires_at=now + timedelta(seconds=settings.OAUTH_LINK_REQUEST_SECONDS),
        )
        kept = list(
            own.order_by("-pk").values_list("pk", flat=True)[
                :MAX_LINK_REQUESTS_PER_ACCOUNT
            ]
        )
        own.exclude(pk__in=kept).delete()
    return handle


def live_link_request(
    account: "_User", handle: str, *, lock: bool = False
) -> LinkRequest | None:
    """The Account's own unexpired request with ``handle``, or None.

    With ``lock``, the row is locked ``FOR UPDATE`` (only the row, not its
    application); call it inside a transaction.
    """
    if not is_handle(handle):
        return None
    rows = LinkRequest.objects.filter(
        handle_hash=hash_handle(handle),
        account_id=account.pk,
        expires_at__gt=timezone.now(),
    )
    if lock:
        rows = rows.select_for_update(of=("self",))
    return rows.select_related("application").first()


def delete_expired_link_requests() -> None:
    """Delete every expired request (the daily token sweep)."""
    LinkRequest.objects.filter(expires_at__lte=timezone.now()).delete()


def delete_ended_assistant_consents() -> None:
    """Delete every consent for an AI assistant whose connection ended (the
    daily token sweep, #944). Each approval writes ``granted_at`` again, and
    it never lets a later request through, so nothing relies on an old one."""
    LinkConsent.objects.filter(
        application__is_assistant=True,
        granted_at__lte=timezone.now() - assistant_connections.CONNECTION_LIFETIME,
    ).delete()


def issuer(request: HttpRequest) -> str:
    """The RFC 9207 issuer django-oauth-toolkit puts on its authorization
    responses, for ``request``."""
    value: str = oauth2_settings.oauth2_authorization_server_issuer(request)
    return value


def redirect_with(
    uri: str, params: Sequence[tuple[str, str]], iss: str | None = None
) -> str:
    """``uri`` with ``params`` and, when given, ``iss`` appended to its
    query. The registered query is kept exactly as registered, never
    decoded or encoded again."""
    parts = urlsplit(uri)
    added = urlencode([*params, *([("iss", iss)] if iss is not None else [])])
    query = "&".join(part for part in (parts.query, added) if part)
    return urlunsplit(parts._replace(query=query))


def error_redirect(redirect_uri: str, error: str, state: str | None, iss: str) -> str:
    """The redirect URI with ``error``, the ``state`` when there is one,
    and ``iss``."""
    params = [("error", error)]
    if state:
        params.append(("state", state))
    return redirect_with(redirect_uri, params, iss)


def approve_link_request(request: HttpRequest, account: "_User", handle: str) -> str:
    """Approve the Account's request with ``handle`` on the consent page;
    the URL to send the browser to, with the code (or oauthlib's error).

    Records the Link Consent when a code is issued. Raises
    ``LinkRequestNotFound`` or ``LinkNotAllowed``. See the module
    docstring for the rules.
    """
    url = _approve(request, account, handle, remembered=False)
    if url is None:  # Only the remembered approval returns None.
        raise LinkRequestNotFound
    return url


def approve_remembered_link_request(
    request: HttpRequest, account: "_User", handle: str
) -> str | None:
    """Approve the Account's request with ``handle`` at the authorize step,
    because a Link Consent covers it; the URL to send the browser to, with
    the code (or oauthlib's error).

    None when no current consent covers it under the locks, or the Account
    may not link: the request then stays for the consent page. None too
    when oauthlib will not redirect at all (the client or the redirect URI
    is no longer valid): the request is already deleted then, so the
    consent page finds none. Never writes the consent. See the module
    docstring.
    """
    try:
        return _approve(request, account, handle, remembered=True)
    except (LinkRequestNotFound, LinkNotAllowed):
        return None


def consent_covers(
    account: "_User", application: "PartnerApplication", scopes: Sequence[str]
) -> bool:
    """Whether the Account's Link Consent for ``application`` covers
    ``scopes``: given after the application's linking approval as
    ``application`` holds it, and holding every one of them. Never for no
    scopes, and never for an AI assistant, which asks every time (#943).
    Only a precheck: the approval reads it again under its locks.
    """
    if application.is_assistant:
        return False
    return _covers(account.pk, application.pk, application.linking_approved_at, scopes)


def _covers(
    account_id: Any,
    application_id: Any,
    approved_at: datetime | None,
    scopes: Sequence[str],
) -> bool:
    if not scopes or approved_at is None:
        return False
    consent = (
        LinkConsent.objects.filter(
            account_id=account_id,
            application_id=application_id,
            granted_at__gt=approved_at,
        )
        .only("scope")
        .first()
    )
    return consent is not None and set(scopes) <= set(consent.scope.split())


def _hold_application(application_id: Any) -> datetime | None:
    """Lock the application row ``FOR SHARE`` and return its current
    ``linking_approved_at``.

    Call inside the approval's transaction, after the request row lock and
    before any Link Consent is read or written. Suspension, revocation,
    and the linking approval lock the row ``FOR UPDATE``, so they wait for
    the approval, and an approval that waited on one reads its committed
    value. Django has no share modes, so this is raw SQL.
    """
    table = connection.ops.quote_name(PartnerApplication._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT linking_approved_at FROM {table} WHERE id = %s FOR SHARE",  # noqa: S608 - table name from the model, value is a parameter
            [application_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise LinkRequestNotFound
    approved_at: datetime | None = row[0]
    return approved_at


def _approve(
    request: HttpRequest, account: "_User", handle: str, *, remembered: bool
) -> str | None:
    """Both approvals: the consent page's (``remembered`` False, which
    records the consent) and the authorize step's (True, which needs a
    consent that covers the request, read again under the locks, and
    returns None without one)."""
    iss = issuer(request)
    with transaction.atomic():
        if not hold_active_account(account.pk):
            raise LinkRequestNotFound
        link = live_link_request(account, handle, lock=True)
        if link is None:
            raise LinkRequestNotFound
        approved_at = _hold_application(link.application_id)
        player = (
            Player.objects.select_related("account")
            .filter(account_id=account.pk)
            .first()
        )
        if player is None:
            raise LinkNotAllowed(LINK_NOT_ALLOWED_NO_PLAYER)
        if not shared_with_partners(player):
            raise LinkNotAllowed(LINK_NOT_ALLOWED_NOT_SHARED)
        scopes = link.scope.split()
        # An AI assistant asks every time (#943). The mark never changes on
        # an approved application, so the row read with the request is enough.
        if remembered and (
            link.application.is_assistant
            or not _covers(account.pk, link.application_id, approved_at, scopes)
        ):
            return None
        link.delete()
        added = _authorization_response(request, account, link)
        issued = added is not None and _issued_code(added)
        if issued:
            if not remembered:
                _record_consent(account, link, approved_at, scopes)
            record_event(
                action=AuditAction.OAUTH_LINK_AUTHORIZE,
                target=player,
                actor=account,
                after={
                    "client_id": link.application.client_id,
                    "scopes": sorted(scopes),
                    "consent": CONSENT_REMEMBERED if remembered else CONSENT_GIVEN,
                },
            )
    if added is None:
        raise LinkRequestNotFound
    return redirect_with(link.redirect_uri, added, iss)


def _record_consent(
    account: "_User",
    link: LinkRequest,
    approved_at: datetime | None,
    scopes: Sequence[str],
) -> None:
    """Write the Account's Link Consent for the request's application
    after the player approved ``scopes``, inside the approval's
    transaction and under its application hold (``approved_at`` is the
    value read there): the union with the stored scopes while the stored
    consent is current (given after the linking approval), else a fresh
    one. Always a fresh one for an AI assistant (#944). Nothing when the request was made at or before the current linking
    approval: the player saw a page from before it."""
    if approved_at is None or link.created_at <= approved_at:
        return
    now = timezone.now()
    rows = LinkConsent.objects.select_for_update().filter(
        account_id=account.pk, application_id=link.application_id
    )
    consent = rows.first()
    if consent is None:
        try:
            with transaction.atomic():
                LinkConsent.objects.create(
                    account=account,
                    application_id=link.application_id,
                    scope=" ".join(sorted(set(scopes))),
                    first_granted_at=now,
                    granted_at=now,
                )
            return
        except IntegrityError:
            # Another approval by the same Account created it meanwhile.
            consent = rows.get()
    current = consent.granted_at > approved_at and not link.application.is_assistant
    kept = set(consent.scope.split()) if current else set()
    consent.scope = " ".join(sorted(kept | set(scopes)))
    if not current:
        consent.first_granted_at = now
    consent.granted_at = now
    consent.save(update_fields=["scope", "first_granted_at", "granted_at"])


def deny_link_request(request: HttpRequest, account: "_User", handle: str) -> str:
    """Deny the Account's request with ``handle``; the URL to send the
    browser to, with ``error=access_denied``. Raises
    ``LinkRequestNotFound``, also for a redirect URI no longer registered
    (the row is deleted either way)."""
    with transaction.atomic():
        link = live_link_request(account, handle, lock=True)
        if link is None:
            raise LinkRequestNotFound
        link.delete()
    if not link.application.redirect_uri_registered(link.redirect_uri):
        raise LinkRequestNotFound
    return error_redirect(
        link.redirect_uri, "access_denied", link.state or None, issuer(request)
    )


def _issued_code(added: Sequence[tuple[str, str]]) -> bool:
    """Whether the parameters oauthlib added carry a code, not an error."""
    names = {name for name, _ in added}
    return "code" in names and "error" not in names


def _authorization_response(
    request: HttpRequest, account: "_User", link: LinkRequest
) -> list[tuple[str, str]] | None:
    """The parameters oauthlib's authorization response for ``link`` adds
    to the redirect URI, built from the stored values only (never the HTTP
    request's query or body): the code and ``state``, or oauthlib's error.
    None when oauthlib will not redirect (the client or redirect URI is no
    longer valid)."""
    core: Any = get_oauthlib_core()
    credentials: dict[str, Any] = {
        "client_id": link.application.client_id,
        "redirect_uri": link.redirect_uri,
        "response_type": "code",
        "state": link.state or None,
        "code_challenge": link.code_challenge,
        "code_challenge_method": link.code_challenge_method,
        "user": account,
    }
    if link.resource:
        # As django-oauth-toolkit stores it on the code (#943).
        credentials["resource"] = [link.resource]
    try:
        headers, _body, _status = core.server.create_authorization_response(
            uri=request.build_absolute_uri(request.path),
            http_method="POST",
            body="",
            headers=core.extract_headers(request),
            scopes=link.scope.split(),
            credentials=credentials,
        )
    except FatalClientError:
        return None
    except OAuth2Error as error:
        return list(error.twotuples)
    location: str | None = headers.get("Location")
    if location is None:
        return None
    # oauthlib appends its parameters after the registered query's own,
    # each parsed the same way (parse_qsl, blank values kept).
    registered = parse_qsl(urlsplit(link.redirect_uri).query, keep_blank_values=True)
    sent = parse_qsl(urlsplit(location).query, keep_blank_values=True)
    return sent[len(registered) :]
