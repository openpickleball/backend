"""OPEN's OAuth rules (issue #28, ADR 0068; Log in with OPEN, #75).

Settings name these classes in ``OAUTH2_PROVIDER``
(``SCOPES_BACKEND_CLASS`` and ``OAUTH2_VALIDATOR_CLASS``), so
django-oauth-toolkit applies them at ``/oauth/token/``, and oauthlib
applies them at ``/oauth/authorize/`` and when a player approves a
consent request (``apps.partners.linking``):

- Only the grant types in ``ISSUED_GRANT_TYPES`` are issued: client
  credentials, and, for Log in with OPEN (#75), the authorization code
  and refresh token grants. Any other grant is refused before
  django-oauth-toolkit's own check, whatever grant type the application
  is registered for, and the password grant never checks an Account's
  password.
- Only an approved Partner Application gets a token: an unapproved,
  suspended, or revoked one (``is_approved``, #29), and one still marked
  ``is_sandbox`` outside a sandbox deployment (#74, ADR 0114), gets 400
  ``unauthorized_client``. An AI assistant in any of these states is no
  known client, so it gets 401 ``invalid_client`` instead (#942).
  The authorization code and refresh token grants also need the Log in
  with OPEN approval and a confidential
  client, or an approved AI assistant (``apps.partners.scopes.linking_scopes_for``); that approval,
  not the grant type the application was registered for, is their gate.
  ``code`` is the only response type, through the same gate. Which
  rules apply is told by the endpoint the request came to, never by a
  parameter: at the token endpoint the grant type alone, whatever
  ``response_type`` it carries; at authorize and consent approval the
  linking rules always (the authorize view refuses a ``grant_type``).
- A redirect URI matches only as the exact string of a registered one:
  no case folding of the scheme or host, and no other normalizing.
- A public client is refused everywhere (#75, owner decision 5): unknown
  at authorize, and never authenticated at the token or revoke endpoint,
  with or without a secret. The one exception is an approved AI assistant
  (``_assistant_client``, #942, ADR 0159): marked as one by the approval
  service, approved for production and for Log in with OPEN, and still a
  public client. With its client id and no secret it may ask for a
  player's authorization, exchange its code, refresh its token, and
  revoke its own tokens (RFC 7009), and nothing else. Every other token
  request authenticates the client with its secret, and an assistant that
  sends any secret, blank or its own stored one included, in the body or
  a Basic header, is refused.
- A client credentials request must name its scopes, none of them twice,
  and every one must be in the application's Scope Set
  (``apps.partners.scopes.scopes_for``), or it gets 400 ``invalid_scope``.
  No scope is given by default. An authorization request (#75) must name
  only scopes the application may hold for a player
  (``linking_scopes_for``), by the same rules.
- An authorization code (#75) is exchanged only with its PKCE S256
  verifier (no challenge, a ``plain`` one, or a wrong or missing verifier
  is refused), within ``AUTHORIZATION_CODE_EXPIRE_SECONDS``, once
  (django-oauth-toolkit deletes it), by the application it was issued
  to, for an Account that is still active, and only when its scopes are
  ones the application may hold for a player; otherwise 400 ``invalid_grant``
  (``invalid_request`` for a missing verifier or a changed redirect URI).
  The exchange runs in one transaction that locks the code's Account and
  application ``FOR KEY SHARE``, then the code's row ``FOR UPDATE``
  (parents first, as the reviews and Account deletion lock), so two
  exchanges of one code never both get a token and none deadlocks.
  The redirect URI must be named and be the code's stored one as the
  exact string. A refresh locks its Account and application first too.
- An AI assistant gets a token only for OPEN's MCP server (#943, ADR
  0159): one ``resource``, ``ASSISTANT_RESOURCE`` as the whole string, and
  the scope ``players:read`` alone. Each step checks it: authorize and
  consent approval (``validate_scopes``, which also needs a ``state``),
  the exchange, each refresh, and the save. Another ``resource``, none, or
  a second one gets 400 ``invalid_target``. A code or refresh token stored
  for anything else gets 400 ``invalid_grant``: django-oauth-toolkit reads
  an empty stored resource as one that is good anywhere.
- An AI assistant's sign-in ends 90 days after the player allowed it (#944,
  ADR 0191, ``apps.partners.assistant_connections``). The exchange stores
  when the player allowed it, the code's ``created``, for the new token
  family. A refresh needs that row and at least a second left, or it gets
  400 ``invalid_grant``, and never moves the end. An access token expires no
  later than the end, in its row and in ``expires_in``.
- A refreshed token keeps only the original scopes the application still
  holds: those of ``linking_scopes_for`` for a player's token, the Scope
  Set otherwise. When it holds none of them, or the refresh names a scope
  twice, it gets 400 ``invalid_scope`` and nothing is issued or rotated:
  oauthlib's refresh grant never calls ``validate_scopes``. A refresh
  token of an Account that is no longer active gets ``invalid_grant``.
  Refresh tokens rotate, and a replayed one revokes its family
  (``REFRESH_TOKEN_REUSE_PROTECTION``), only when the application it was
  issued to sends it: from any other it gets ``invalid_grant`` and ends
  nothing (#942). The refresh token row is read
  again ``FOR UPDATE`` after the Account and application holds, so one
  revoked meanwhile (a player who removed the app, #77) gets
  ``invalid_grant`` and no token. Of two refreshes of one token that both
  read it before either commits, the second waits for the first, finds
  the token rotated, and gets ``invalid_grant`` without ending the family
  (#676). One that reads the token after the first has committed finds
  it revoked: that is a replay, and it ends the family.

- After the owner rotates the client secret (#118,
  ``apps.partners.secrets``), the previous secret also authenticates the
  application until its overlap ends: only as a hash
  (``PartnerApplication.previous_secret_matches``), never as plain text,
  never when blank. Neither secret is ever logged.
- django-oauth-toolkit checks the secret against a copy of the
  application loaded with no lock, so a rotation or revocation can
  commit between that check and the token's save. Every token save of a
  request that authenticated with a secret therefore reads the
  application row again ``FOR KEY SHARE``, which waits for a rotation or
  revocation holding it ``FOR UPDATE`` but not for other token saves,
  and stores the token only while the hash the request matched is still
  the current secret, or is now the previous one with its overlap not
  ended. Otherwise the client gets 401 ``invalid_client`` and no token,
  so a revocation that raced the request never leaves a token behind; a
  revocation that comes later waits for the save and then ends the
  token. A token save for a request that matched no secret at all, or
  whose client is not a Partner Application, is refused the same way
  (#75), unless ``authenticate_client_id`` let in an AI assistant for one
  of the two player grants (#942). Then the locked read must still find an
  approved assistant.
  The same locked read also rereads the approval: a token for a player
  is stored only while the application may still link
  (``linking_scopes_for``), and a client credentials token only while it
  is approved, so a withdrawal, suspension, or revocation that commits
  after validation leaves no token either (401 ``invalid_client``).

``PartnerAuth`` checks the held scopes again on every request (the Scope
Set, or ``linking_scopes_for`` for a player's token), so a token issued
before the application lost a scope reaches nothing it lost.
"""

import copy
import hashlib
from contextvars import ContextVar
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import get_grant_model, get_refresh_token_model
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.scopes import BaseScopes
from oauthlib.oauth2.rfc6749.errors import (  # type: ignore[import-untyped]
    InvalidClientError,
    InvalidGrantError,
    InvalidRequestError,
    InvalidScopeError,
)

from apps.accounts.locks import hold_active_account
from apps.partners import assistant_connections
from apps.partners.emails import send_assistant_connected_email
from apps.partners.scopes import (
    ASSISTANT_RESOURCE,
    ASSISTANT_SCOPES,
    SCOPE_DESCRIPTIONS,
    linking_scopes_for,
    scopes_for,
)
from apps.partners.throttles import AssistantLimitReached, assistant_throttle

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

# The grant types the token endpoint issues. Read on each request.
ISSUED_GRANT_TYPES = frozenset(
    {"client_credentials", "authorization_code", "refresh_token"}
)
# The grants that issue a token for a player (Log in with OPEN, #75).
PLAYER_GRANTS = frozenset({"authorization_code", "refresh_token"})
# The only PKCE method a code is exchanged with (RFC 9700).
_PKCE_METHOD = "S256"
# django-oauth-toolkit's AbstractApplication.CLIENT_CONFIDENTIAL.
_CONFIDENTIAL = "confidential"
# django-oauth-toolkit's AbstractApplication.CLIENT_PUBLIC.
_PUBLIC = "public"

# The oauthlib request being authenticated, for ``_check_secret``, which
# django-oauth-toolkit calls with only the two secrets. Set only around
# ``authenticate_client``, so it never outlives one call.
_authenticating: ContextVar[Any] = ContextVar("partner_authenticating", default=None)
# The oauthlib request attribute naming the stored hash, current or
# previous, that let the request in, checked again when its token is
# saved.
_MATCHED_HASH = "open_matched_secret_hash"
# The oauthlib request attribute holding the row id of the approved AI
# assistant that ``authenticate_client_id`` let in with no secret (#942),
# checked again when its token is saved.
_ASSISTANT_CLIENT = "open_assistant_client"
# The oauthlib request attribute holding when the player allowed the AI
# assistant's sign-in that the code or refresh token belongs to (#944). Set
# for an assistant only, and read with ``_noted`` only.
_ALLOWED_AT = "open_allowed_at"


class InvalidResource(InvalidRequestError):  # type: ignore[misc]
    """400 ``invalid_target`` (RFC 8707) for a ``resource`` with a NUL, or
    one that cannot be parsed as a URI."""

    error = "invalid_target"
    description = "A resource must be a valid absolute URI."


class WrongAssistantResource(InvalidResource):
    """400 ``invalid_target`` for an AI assistant's request that does not
    name OPEN's MCP server once, and nothing else (#943)."""

    description = "An AI assistant must name one resource, OPEN's MCP server."


class _RaisedFromSave:
    """Headers for an error raised from a token save, where
    django-oauth-toolkit answers with only the error's own: those oauthlib
    gives every token error response."""

    @property
    def headers(self) -> dict[str, str]:
        own: dict[str, str] = super().headers  # type: ignore[misc]
        return {
            "Content-Type": "application/json",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            **own,
        }


class ClientNotAuthenticated(_RaisedFromSave, InvalidClientError):  # type: ignore[misc]
    """401 ``invalid_client`` raised from a token save for a request whose
    client is not, or is no longer, authenticated."""


class ConnectionEnded(_RaisedFromSave, InvalidGrantError):  # type: ignore[misc]
    """400 ``invalid_grant`` raised from a token save: the AI assistant's
    connection ended after its code or refresh token was checked (#944)."""


class PreviousSecretEnded(ClientNotAuthenticated):
    """The secret the request matched ended before its token was saved
    (#118): a revocation, a rotation with no overlap, or a second rotation.
    """


class ApplicationNoLongerAllowed(ClientNotAuthenticated):
    """The application lost what the token needs before it was saved
    (#75): its Log in with OPEN approval, for a player's token, or its
    approval (a suspension or revocation), for any token."""


def _has_nul(value: Any) -> bool:
    """Whether a parameter holds a NUL, which Postgres takes in no text:
    a query with one fails."""
    return isinstance(value, str) and "\x00" in value


def _application(client: Any) -> "PartnerApplication | None":
    """``client`` when it is a Partner Application, else None."""
    from apps.partners.models import PartnerApplication

    return client if isinstance(client, PartnerApplication) else None


def _player_client(application: "PartnerApplication | None") -> bool:
    """Whether ``application`` may hold tokens for players now: approved,
    approved for Log in with OPEN, and a confidential client, or a public
    one for an AI assistant (#942)."""
    return bool(linking_scopes_for(application))


def _assistant_client(application: "PartnerApplication | None") -> bool:
    """Whether ``application`` is an approved AI assistant (#942), OPEN's
    only client that needs no secret: marked as one, a public client, and
    allowed to hold tokens for players now."""
    return (
        application is not None
        and application.is_assistant
        and application.client_type == _PUBLIC
        and _player_client(application)
    )


def _at(request: Any, view: str) -> bool:
    """Whether ``request`` came to the OAuth ``view``, told by the path it
    was sent to, never by a parameter."""
    try:
        path = urlsplit(str(getattr(request, "uri", "") or "")).path
    except ValueError:
        return False
    return path == reverse(f"oauth2_provider:{view}")


def _at_token_endpoint(request: Any) -> bool:
    """Whether ``request`` came to ``/oauth/token/``."""
    return _at(request, "token")


def _sends_a_secret(request: Any) -> bool:
    """Whether ``request`` tries to authenticate its client with a secret:
    a ``client_secret`` parameter, blank or repeated ones included, or a
    Basic ``Authorization`` header, however it is written."""
    parameters = [*(request.decoded_body or []), *request.uri_query_params]
    if any(name == "client_secret" for name, _value in parameters):
        return True
    header = str(request.headers.get("HTTP_AUTHORIZATION") or "")
    return header.strip().lower().startswith("basic")


def _may_send_no_secret(request: Any) -> bool:
    """Whether ``request`` is of the only kind that needs no client secret,
    and only from an AI assistant (#942): one that sends none, for a player
    grant at the token endpoint or to the revoke endpoint."""
    if _sends_a_secret(request):
        return False
    if _at_token_endpoint(request):
        return getattr(request, "grant_type", None) in PLAYER_GRANTS
    return _at(request, "revoke-token")


def _noted(request: Any, name: str) -> Any:
    """What the validator noted on ``request`` under ``name``, or None.
    Never ``getattr``, which answers with a request parameter of the same
    name when nothing was noted."""
    return vars(request).get(name)


def _named_resources(request: Any) -> list[Any]:
    """Every ``resource`` of ``request``, repeated ones included: those the
    consent approval set on it, else the ones sent in the query and the
    body, in order."""
    noted = _noted(request, "resource")
    if noted is not None:
        return list(noted) if isinstance(noted, list) else [noted]
    sent = [*request.uri_query_params, *(request.decoded_body or [])]
    return [value for name, value in sent if name == "resource"]


def _check_assistant_resource(request: Any) -> None:
    """Refuse an AI assistant's request that does not name OPEN's MCP
    server once, as the whole string, and nothing else (#943)."""
    if _named_resources(request) != [ASSISTANT_RESOURCE]:
        raise WrongAssistantResource(request=request)


def _check_assistant_token_request(request: Any) -> None:
    """The ``resource`` and ``scope`` of an AI assistant's exchange or
    refresh (#943). The scope may be left out, and a blank one, spaces
    included, is left out (RFC 6749, section 3.2)."""
    _check_assistant_resource(request)
    if isinstance(request.scope, str) and not request.scope.strip():
        request.scope = None
    if request.scope and not _is_assistant_scope(request.scope):
        raise InvalidScopeError(request=request)


def _is_assistant_scope(scope: Any) -> bool:
    """Whether ``scope``, a stored or sent string, is exactly the scope an
    AI assistant holds."""
    return isinstance(scope, str) and scope == " ".join(ASSISTANT_SCOPES)


def _for_player(request: Any) -> bool:
    """Whether ``request`` asks for a token for a player. At the token
    endpoint, one of the player grants, by its grant type alone.
    Anywhere else (authorize, and a player's consent approval) always:
    only ``code`` is served there, and a ``grant_type`` parameter never
    picks the rules (the authorize view refuses one)."""
    if _at_token_endpoint(request):
        return getattr(request, "grant_type", None) in PLAYER_GRANTS
    return True


def _saves_player_token(request: Any) -> bool:
    """Whether the token being saved is for a player: a player grant, or
    any token with an Account."""
    return (
        getattr(request, "grant_type", None) in PLAYER_GRANTS
        or getattr(request, "user", None) is not None
    )


def _is_confidential(client: Any) -> bool:
    application = _application(client)
    return application is not None and application.client_type == _CONFIDENTIAL


# The columns a token save reads again under the row's share lock.
_REREAD_COLUMNS = (
    "client_secret",
    "previous_client_secret",
    "previous_client_secret_expires_at",
    "approved_at",
    "suspended_at",
    "revoked_at",
    # Part of is_approved's rule outside a sandbox deployment (ADR 0114).
    "is_sandbox",
    "client_type",
    "linking_approved_at",
    "is_assistant",
)


def _stored(application: "PartnerApplication") -> "PartnerApplication | None":
    """A copy of ``application`` with ``_REREAD_COLUMNS`` as stored now,
    read under ``FOR KEY SHARE``; None when the row is gone. Call inside
    the token's save transaction. Django has no share modes, so this is
    raw SQL, as in ``apps.accounts.locks.hold_active_account``."""
    table = connection.ops.quote_name(application._meta.db_table)
    columns = ", ".join(connection.ops.quote_name(c) for c in _REREAD_COLUMNS)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {columns} FROM {table} WHERE id = %s FOR KEY SHARE",  # noqa: S608 - table from the model, columns from a constant
            [application.pk],
        )
        row = cursor.fetchone()
    if row is None:
        return None
    current = copy.copy(application)
    for column, value in zip(_REREAD_COLUMNS, row, strict=True):
        setattr(current, column, value)
    return current


def _still_matches(stored: "PartnerApplication", matched: str) -> bool:
    """Whether ``matched`` is still the stored client secret, or the
    stored previous secret with its overlap not ended."""
    if matched == stored.client_secret:
        return True
    expires = stored.previous_client_secret_expires_at
    return (
        bool(stored.previous_client_secret)
        and matched == stored.previous_client_secret
        and expires is not None
        and expires > timezone.now()
    )


class PartnerScopes(BaseScopes):
    """Scopes from ``apps.partners.scopes``: each application's Scope Set."""

    def get_all_scopes(self) -> dict[str, str]:
        return {scope.value: text for scope, text in SCOPE_DESCRIPTIONS.items()}

    def get_available_scopes(
        self, application: Any = None, request: Any = None, *args: Any, **kwargs: Any
    ) -> list[str]:
        return sorted(scope.value for scope in scopes_for(_application(application)))

    def get_default_scopes(
        self, application: Any = None, request: Any = None, *args: Any, **kwargs: Any
    ) -> list[str]:
        return []


class PartnerOAuth2Validator(OAuth2Validator):
    """django-oauth-toolkit's validator with OPEN's grant and scope rules."""

    def authenticate_client(self, request: Any, *args: Any, **kwargs: Any) -> bool:
        """django-oauth-toolkit's client authentication, with the request
        kept for ``_check_secret`` during the call only."""
        token = _authenticating.set(request)
        try:
            authenticated: bool = super().authenticate_client(request, *args, **kwargs)
        finally:
            _authenticating.reset(token)
        # A public client is refused, with or without a secret (#75), an AI
        # assistant that sends one included (#942).
        return authenticated and _is_confidential(request.client)

    def _authenticate_basic_auth(self, request: Any) -> bool:
        """django-oauth-toolkit's check of a Basic header, always read as
        ``DEFAULT_CHARSET`` (#942). The library asks the request for its
        ``encoding``, and oauthlib answers with a body parameter of that
        name, so the client chose, and an unknown one failed. A value
        outside ASCII is no base64, and authenticates nobody."""
        request.encoding = None
        if not (self._extract_basic_auth(request) or "").isascii():
            return False
        authenticated: bool = super()._authenticate_basic_auth(request)
        return authenticated

    def _load_application(self, client_id: Any, request: Any) -> Any | None:
        """django-oauth-toolkit's lookup, where a client id with a NUL is
        unknown (#942). Postgres takes no NUL in text, so the query would
        fail. Every lookup the validator makes comes here;
        ``AuthorizeView._error`` makes its own, for a client found here."""
        if _has_nul(client_id):
            request.client = None
            return None
        return super()._load_application(client_id, request)

    def _validate_resource_uris(self, request: Any, resources: Any) -> None:
        """django-oauth-toolkit's check, where two more resources are not
        valid (#942): one with a NUL, which the token's row could not
        store, and one ``urlsplit`` cannot parse, on which it fails."""
        for resource in resources:
            if _has_nul(resource):
                raise InvalidResource(request=request)
            try:
                urlsplit(str(resource))
            except ValueError:
                raise InvalidResource(request=request) from None
        super()._validate_resource_uris(request, resources)

    def client_authentication_required(
        self, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """False only for a request that ``authenticate_client_id`` lets
        in: an approved AI assistant's, with no secret (#942). True for any
        other, so no other client gets a token by its client id alone (#75,
        owner decision 5)."""
        client_id = getattr(request, "client_id", None)
        return not self.authenticate_client_id(client_id, request)

    def authenticate_client_id(
        self, client_id: Any, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """Only an approved AI assistant (``_assistant_client``, #942), and
        only for a request that sends no secret to exchange a code, refresh
        a token, or revoke one (``_may_send_no_secret``). Notes the
        assistant on the request, for the token's save. No other client is
        authenticated by its client id alone."""
        if not client_id or not _may_send_no_secret(request):
            return False
        application = _application(self._load_application(client_id, request))
        if application is None or not _assistant_client(application):
            return False
        setattr(request, _ASSISTANT_CLIENT, application.pk)
        return True

    def validate_client_id(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """At authorize, a confidential Partner Application, or an approved
        AI assistant (#942): any other public client is as unknown as a
        client id that does not exist (#75)."""
        loaded: bool = super().validate_client_id(client_id, request, *args, **kwargs)
        return loaded and (
            _is_confidential(request.client)
            or _assistant_client(_application(request.client))
        )

    def _check_secret(self, provided_secret: Any, stored_secret: Any) -> bool:
        """True for the current secret, or, while its overlap lasts, the
        previous one of the application being authenticated (#118).

        The previous secret is tried only when ``stored_secret`` is the
        current secret of the application django-oauth-toolkit loaded for
        this request, so it never lets in another client.
        """
        request = _authenticating.get()
        application = _application(getattr(request, "client", None))
        if super()._check_secret(provided_secret, stored_secret):
            if application is not None:
                setattr(request, _MATCHED_HASH, stored_secret)
            return True
        if application is None or stored_secret != application.client_secret:
            return False
        if not application.previous_secret_matches(provided_secret, now=timezone.now()):
            return False
        setattr(request, _MATCHED_HASH, application.previous_client_secret)
        return True

    def _save_bearer_token(
        self, token: Any, request: Any, *args: Any, **kwargs: Any
    ) -> Any:
        """Save the token, after checking the client again (#118, #942).

        Runs in ``save_bearer_token``'s transaction. A request whose client
        is not a Partner Application, or that matched no client secret
        (#75) and is not a player grant of an AI assistant that
        ``authenticate_client_id`` let in (#942), gets
        ``ClientNotAuthenticated`` (401 ``invalid_client``) and nothing is
        stored. Otherwise the application row is read again ``FOR KEY
        SHARE`` (it waits for a rotation or revocation holding it ``FOR
        UPDATE``, not for other token saves). It must still be an approved
        AI assistant when the request had no secret
        (``ApplicationNoLongerAllowed``). The hash any other request
        matched must still be the stored client secret, or the stored
        previous secret with its overlap not ended; otherwise
        ``PreviousSecretEnded`` (401 ``invalid_client``) and nothing is
        stored. The same read rereads the approval: a player's token
        needs the application to hold scopes for a player still
        (``linking_scopes_for``), any other token needs ``is_approved``;
        otherwise ``ApplicationNoLongerAllowed`` (401 ``invalid_client``)
        and nothing is stored. A revocation, suspension, or withdrawal
        that comes later waits for this commit and then ends the token.

        An AI assistant's token is stored only for OPEN's MCP server and
        the scope ``players:read`` (#943). The checks before this one
        refuse anything else, so this is the last line of defence. It also
        needs the noted start of its connection, and ``expires_in``, which
        the client reads from the same ``token``, is cut to the seconds left.
        With less than one left, ``ConnectionEnded`` (400
        ``invalid_grant``) and nothing is stored (#944). Then the request is
        counted against the assistant's own limit, and
        ``AssistantLimitReached`` past it undoes the whole request.
        """
        matched = _noted(request, _MATCHED_HASH)
        application = _application(request.client)
        if application is None:
            raise ClientNotAuthenticated(request=request)
        if matched is None and (
            _noted(request, _ASSISTANT_CLIENT) != application.pk
            or request.grant_type not in PLAYER_GRANTS
        ):
            raise ClientNotAuthenticated(request=request)
        stored = _stored(application)
        if matched is None:
            if stored is None or not _assistant_client(stored):
                raise ApplicationNoLongerAllowed(request=request)
        elif stored is None or not _still_matches(stored, matched):
            raise PreviousSecretEnded(request=request)
        if _saves_player_token(request):
            if not linking_scopes_for(stored):
                raise ApplicationNoLongerAllowed(request=request)
        elif not stored.is_approved:
            raise ApplicationNoLongerAllowed(request=request)
        if stored.is_assistant and not (
            _named_resources(request) == [ASSISTANT_RESOURCE]
            and _is_assistant_scope(token.get("scope"))
        ):
            raise ClientNotAuthenticated(request=request)
        if stored.is_assistant:
            allowed_at = _noted(request, _ALLOWED_AT)
            if allowed_at is None:
                raise ClientNotAuthenticated(request=request)
            left = assistant_connections.seconds_left(allowed_at)
            if left < 1:
                raise ConnectionEnded(request=request)
            token["expires_in"] = min(token["expires_in"], left)
        # django-oauth-toolkit reads this one with getattr, which answers with
        # a request parameter of that name when the validator noted none.
        request.refresh_token_instance = _noted(request, "refresh_token_instance")
        # After every check, so junk never uses up an assistant's limit.
        if stored.is_assistant and not assistant_throttle.allow_bucket(str(stored.pk)):
            raise AssistantLimitReached(assistant_throttle.wait())
        return super()._save_bearer_token(token, request, *args, **kwargs)

    def _create_access_token(
        self, expires: Any, request: Any, token: Any, source_refresh_token: Any = None
    ) -> Any:
        """django-oauth-toolkit's row. An AI assistant's expires no later
        than its connection ends (#944)."""
        allowed_at = _noted(request, _ALLOWED_AT)
        if allowed_at is not None:
            expires = min(expires, assistant_connections.ends_at(allowed_at))
        return super()._create_access_token(
            expires, request, token, source_refresh_token=source_refresh_token
        )

    def _create_refresh_token(
        self,
        request: Any,
        refresh_token_code: Any,
        access_token: Any,
        previous_refresh_token: Any,
    ) -> Any:
        """django-oauth-toolkit's row. An AI assistant's first one, from its
        code, starts the connection and emails the player once the exchange
        commits (#944). A refresh keeps the family and so its connection."""
        stored = super()._create_refresh_token(
            request, refresh_token_code, access_token, previous_refresh_token
        )
        allowed_at = _noted(request, _ALLOWED_AT)
        if allowed_at is not None and not previous_refresh_token:
            assistant_connections.start(stored.token_family, allowed_at)
            transaction.on_commit(
                partial(
                    send_assistant_connected_email,
                    stored.application_id,
                    stored.user_id,
                    timezone.now(),
                    assistant_connections.ends_at(allowed_at),
                )
            )
        return stored

    def validate_redirect_uri(
        self, client_id: str, redirect_uri: str, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """Only the exact string of a registered redirect URI (#75):
        django-oauth-toolkit's own match folds the scheme's and host's
        case."""
        application = _application(request.client)
        return application is not None and application.redirect_uri_registered(
            redirect_uri
        )

    def validate_grant_type(
        self,
        client_id: str,
        grant_type: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        if grant_type not in ISSUED_GRANT_TYPES:
            return False
        application = _application(request.client)
        if application is None or not application.is_approved:
            return False
        if grant_type in PLAYER_GRANTS:
            # The Log in with OPEN approval is the gate (#75), not the
            # grant type the application was registered for: registration
            # makes every application a client credentials one, and a
            # moderator approves linking separately.
            return _player_client(application)
        allowed: bool = super().validate_grant_type(
            client_id, grant_type, client, request, *args, **kwargs
        )
        return allowed

    def validate_user(
        self,
        username: str,
        password: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        """Never: no issued grant signs in an Account with its password.

        oauthlib asks this before it checks the grant type, so without it
        a client could test an Account's password through the password
        grant even though no token is issued.
        """
        return False

    def validate_scopes(
        self,
        client_id: str,
        scopes: list[str],
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        """True when at least one scope is named, none twice, and all are
        held: in ``linking_scopes_for`` for an authorization request (#75),
        in the Scope Set otherwise.

        Then an AI assistant's authorization request must name OPEN's MCP
        server and send a ``state`` (#943). oauthlib asks this for the
        authorize view and again for the consent approval, so a stored
        request is checked too. ``InvalidResource`` or
        ``InvalidRequestError`` goes back to the redirect URI."""
        requested = list(scopes or [])
        if not requested or len(set(requested)) != len(requested):
            return False
        application = _application(client if client is not None else request.client)
        held = (
            linking_scopes_for(application)
            if _for_player(request)
            else scopes_for(application)
        )
        if not all(scope in held for scope in requested):
            return False
        if (
            application is not None
            and application.is_assistant
            and not _at_token_endpoint(request)
        ):
            _check_assistant_resource(request)
            if not (request.state or "").strip():
                raise InvalidRequestError(
                    description="An AI assistant must send a state.", request=request
                )
        return True

    def validate_response_type(
        self,
        client_id: str,
        response_type: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        """``code`` only, and only for an application that may hold tokens
        for players (#75). Never an implicit or hybrid response type."""
        return response_type == "code" and _player_client(_application(client))

    def validate_code(
        self,
        client_id: str,
        code: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        """django-oauth-toolkit's check (the code exists for this client and
        has not expired), and OPEN's (#75): an S256 PKCE challenge, an
        active Account, and scopes, each named once, that the application
        may hold for a player now (``linking_scopes_for``).

        Locks parents first: the code's Account ``FOR KEY SHARE``
        (``hold_active_account``), then its application ``FOR KEY
        SHARE``, then the code's row ``FOR UPDATE``, all until the token
        view's transaction ends. Account deletion locks the Account ``FOR
        UPDATE`` before it deletes the Account's grants and tokens (and
        only then its own applications); a withdrawal, suspension, or
        revocation locks the application ``FOR UPDATE`` before it deletes
        the application's grants. Either way this waits at its first
        parent lock, so neither deadlocks with it. A second
        exchange of the same code waits on the row, then finds it deleted.

        A code with a NUL is unknown, refused before any query (#942).

        An AI assistant's code must be for OPEN's MCP server and hold
        ``players:read`` alone, and its request must name both the same
        way (``_check_assistant_token_request``, #943). Notes when the
        player allowed it, for the connection (#944).
        """
        if _has_nul(code):
            return False
        application = _application(client)
        grants = get_grant_model().objects.filter(code=code, application=client)
        account_id = grants.values_list("user_id", flat=True).first()
        if application is None or account_id is None:
            return False
        if not hold_active_account(account_id) or _stored(application) is None:
            return False
        grant = grants.select_for_update(of=("self",)).select_related("user").first()
        if grant is None or grant.user_id != account_id:
            return False
        if not super().validate_code(client_id, code, client, request, *args, **kwargs):
            return False
        if grant.code_challenge_method != _PKCE_METHOD or not grant.code_challenge:
            return False
        if grant.user is None or not grant.user.is_active:
            return False
        scopes = grant.scope.split()
        held = linking_scopes_for(application)
        if (
            not scopes
            or len(set(scopes)) != len(scopes)
            or not all(scope in held for scope in scopes)
        ):
            return False
        if application.is_assistant:
            if grant.resource != [ASSISTANT_RESOURCE] or not _is_assistant_scope(
                grant.scope
            ):
                return False
            _check_assistant_token_request(request)
            setattr(request, _ALLOWED_AT, grant.created)
        return True

    def confirm_redirect_uri(
        self,
        client_id: str,
        code: str,
        redirect_uri: str,
        client: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        """The token request's redirect URI must be the code's stored one,
        as the exact string (#75)."""
        stored = (
            get_grant_model()
            .objects.filter(code=code, application=client)
            .values_list("redirect_uri", flat=True)
            .first()
        )
        return stored is not None and redirect_uri == stored

    def validate_refresh_token(
        self,
        refresh_token: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        """django-oauth-toolkit's check (rotation and reuse detection
        included), and an Account that is still active (#75).

        Then locks parents first, as ``validate_code`` does: the token's
        Account ``FOR KEY SHARE`` (``hold_active_account``, whose answer
        is the active check), then its application ``FOR KEY SHARE``,
        then the refresh token row ``FOR UPDATE``, the row
        django-oauth-toolkit locks again (with its access token) when it
        saves. Account deletion locks the Account first and then deletes
        its tokens, so it and a refresh that gets this far never deadlock. A
        used token does not get this far: django-oauth-toolkit's check ends
        its family before any hold, which can deadlock with a deletion
        (``apps.partners.linked_apps``, "Some rare cycles").

        django-oauth-toolkit's check ran before the holds, and its save
        does not check ``revoked`` again, so the token row is read again
        under that lock, only while not revoked: a refresh token revoked
        or deleted meanwhile (a player who removed the app, #77, holds
        the Account ``FOR UPDATE`` while it revokes) is refused with
        ``invalid_grant``. Two refreshes of one token that both passed
        the library check (#676) wait for each other here: the second
        finds the token rotated by the first and gets ``invalid_grant``,
        without ending the family, rather than failing in the save.

        Before all of that, a token issued to another application is
        refused (#942): the library finds a token by its value alone, and
        ends the family of a used one before it checks whose it is.

        An AI assistant's token must be for OPEN's MCP server and hold
        ``players:read`` alone, and its request must name both the same
        way (#943). Its connection must not have ended, and a token with no
        connection is refused (#944). Checked last, so a replayed token
        still ends its family.
        """
        checksum = hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()
        if (
            not get_refresh_token_model()
            .objects.filter(token_checksum=checksum, application=client)
            .exists()
        ):
            return False
        valid: bool = super().validate_refresh_token(
            refresh_token, client, request, *args, **kwargs
        )
        if not valid:
            return False
        account = getattr(request, "user", None)
        if account is not None and not hold_active_account(account.pk):
            return False
        application = _application(client if client is not None else request.client)
        if application is not None and _stored(application) is None:
            return False
        checked = getattr(request, "refresh_token_instance", None)
        if checked is None:
            return False
        locked = (
            get_refresh_token_model()
            .objects.select_for_update(of=("self",))
            .filter(pk=checked.pk, revoked__isnull=True)
            .values_list("pk", flat=True)
            .first()
        )
        if locked is None:
            return False
        if application is not None and application.is_assistant:
            if checked.resource != [ASSISTANT_RESOURCE] or not _is_assistant_scope(
                getattr(checked.access_token, "scope", None)
            ):
                return False
            _check_assistant_token_request(request)
            allowed_at = assistant_connections.allowed_at(checked.token_family)
            if allowed_at is None:
                return False
            setattr(request, _ALLOWED_AT, allowed_at)
        return True

    def get_default_redirect_uri(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> None:
        """None: a redirect URI is never filled in for the client (#75).
        The authorize view refuses a request without one, so the token
        request must name it too (RFC 6749, section 4.1.3); oauthlib then
        answers ``invalid_request`` and nothing is stored."""
        return None

    def get_default_scopes(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> list[str]:
        return []

    def get_original_scopes(
        self, refresh_token: str, request: Any, *args: Any, **kwargs: Any
    ) -> list[str]:
        """The refreshed token's scopes that the application still holds:
        those of ``linking_scopes_for`` for a player's token (#75), the
        Scope Set's otherwise.

        Raises ``InvalidScopeError`` (400 ``invalid_scope``) when it holds
        none of them, or when the request names a scope twice, before
        anything is issued or rotated. oauthlib's refresh grant calls this
        before it reads the requested scopes and never calls
        ``validate_scopes``.
        """
        requested = (request.scope or "").strip().split()
        if len(set(requested)) != len(requested):
            raise InvalidScopeError(request=request)
        original = super().get_original_scopes(refresh_token, request, *args, **kwargs)
        names = original.split() if isinstance(original, str) else list(original)
        application = _application(request.client)
        instance = getattr(request, "refresh_token_instance", None)
        held = (
            linking_scopes_for(application)
            if getattr(instance, "user_id", None) is not None
            else scopes_for(application)
        )
        kept = [scope for scope in names if scope in held]
        if not kept:
            raise InvalidScopeError(request=request)
        return kept
