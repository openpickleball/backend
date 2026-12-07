"""OPEN's rules for the token endpoint (issue #28, ADR 0068).

Settings name these classes in ``OAUTH2_PROVIDER``
(``SCOPES_BACKEND_CLASS`` and ``OAUTH2_VALIDATOR_CLASS``), so
django-oauth-toolkit applies them at ``/oauth/token/``:

- Only the grant types in ``ISSUED_GRANT_TYPES`` are issued: client
  credentials, and, for Log in with OPEN (#75), the authorization code
  and refresh token grants. Any other grant is refused before
  django-oauth-toolkit's own check, whatever grant type the application
  is registered for, and the password grant never checks an Account's
  password.
- Only an approved Partner Application gets a token: an unapproved,
  suspended, or revoked one (``is_approved``, #29) gets 400
  ``unauthorized_client``. The authorization code and refresh token
  grants also need the Log in with OPEN approval and a confidential
  client (``apps.partners.scopes.linking_scopes_for``); that approval,
  not the grant type the application was registered for, is their gate.
  ``code`` is the only response type, through the same gate.
- Public clients are refused everywhere (#75, owner decision 5): unknown
  at authorize, and never authenticated at the token or revoke endpoint,
  with or without a secret. Every token request authenticates the client
  with its secret.
- A client credentials request must name its scopes, none of them twice,
  and every one must be in the application's Scope Set
  (``apps.partners.scopes.scopes_for``), or it gets 400 ``invalid_scope``.
  No scope is given by default. An authorization request (#75) must name
  linking scopes only, by the same rules.
- An authorization code (#75) is exchanged only with its PKCE S256
  verifier (no challenge, a ``plain`` one, or a wrong or missing verifier
  is refused), within ``AUTHORIZATION_CODE_EXPIRE_SECONDS``, once
  (django-oauth-toolkit deletes it), by the application it was issued
  to, for an Account that is still active, and only when its scopes are
  linking scopes the application holds; otherwise 400 ``invalid_grant``
  (``invalid_request`` for a missing verifier or a changed redirect URI).
- A refreshed token keeps only the original scopes the application still
  holds: the linking scopes for a player's token, the Scope Set
  otherwise. When it holds none of them, or the refresh names a scope
  twice, it gets 400 ``invalid_scope`` and nothing is issued or rotated:
  oauthlib's refresh grant never calls ``validate_scopes``. A refresh
  token of an Account that is no longer active gets ``invalid_grant``.
  Refresh tokens rotate, and a replayed one revokes its family
  (``REFRESH_TOKEN_REUSE_PROTECTION``).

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
  (#75): every issued grant authenticates the client with its secret.

``PartnerAuth`` checks the Scope Set again on every request, so a token
issued before a set narrowed reaches nothing the application lost.
"""

from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from django.db import connection
from django.utils import timezone
from oauth2_provider.models import get_grant_model
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.scopes import BaseScopes
from oauthlib.oauth2.rfc6749.errors import (  # type: ignore[import-untyped]
    InvalidClientError,
    InvalidScopeError,
)

from apps.partners.scopes import SCOPE_DESCRIPTIONS, linking_scopes_for, scopes_for

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

# The grant types the token endpoint issues. Read on each request.
ISSUED_GRANT_TYPES = frozenset(
    {"client_credentials", "authorization_code", "refresh_token"}
)
# The grants that issue a token for a player (Log in with OPEN, #75).
_PLAYER_GRANTS = frozenset({"authorization_code", "refresh_token"})
# The only PKCE method a code is exchanged with (RFC 9700).
_PKCE_METHOD = "S256"
# django-oauth-toolkit's AbstractApplication.CLIENT_CONFIDENTIAL.
_CONFIDENTIAL = "confidential"

# The oauthlib request being authenticated, for ``_check_secret``, which
# django-oauth-toolkit calls with only the two secrets. Set only around
# ``authenticate_client``, so it never outlives one call.
_authenticating: ContextVar[Any] = ContextVar("partner_authenticating", default=None)
# The oauthlib request attribute naming the stored hash, current or
# previous, that let the request in, checked again when its token is
# saved.
_MATCHED_HASH = "open_matched_secret_hash"


class ClientNotAuthenticated(InvalidClientError):  # type: ignore[misc]
    """401 ``invalid_client`` raised from a token save for a request whose
    client is no longer authenticated by a secret. Raised from the save,
    where django-oauth-toolkit answers with only the error's own headers,
    so it carries the headers oauthlib gives every token error response.
    """

    @property
    def headers(self) -> dict[str, str]:
        own: dict[str, str] = super().headers
        return {
            "Content-Type": "application/json",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            **own,
        }


class PreviousSecretEnded(ClientNotAuthenticated):
    """The secret the request matched ended before its token was saved
    (#118): a revocation, a rotation with no overlap, or a second rotation.
    """


def _application(client: Any) -> "PartnerApplication | None":
    """``client`` when it is a Partner Application, else None."""
    from apps.partners.models import PartnerApplication

    return client if isinstance(client, PartnerApplication) else None


def _player_client(application: "PartnerApplication | None") -> bool:
    """Whether ``application`` may hold tokens for players now: approved,
    approved for Log in with OPEN, and a confidential client."""
    return bool(linking_scopes_for(application))


def _for_player(request: Any) -> bool:
    """Whether ``request`` asks for a token for a player: an authorization
    request (``response_type=code``) or one of the player grants."""
    return (
        getattr(request, "grant_type", None) in _PLAYER_GRANTS
        or getattr(request, "response_type", None) == "code"
    )


def _is_confidential(client: Any) -> bool:
    application = _application(client)
    return application is not None and application.client_type == _CONFIDENTIAL


def _still_matches(application_id: int | None, matched: str) -> bool:
    """Whether ``matched`` is still the application's stored client
    secret, or its previous secret with the overlap not ended, read under
    ``FOR KEY SHARE``. Call inside the token's save transaction. Django
    has no share modes, so this is raw SQL, as in
    ``apps.accounts.locks.hold_active_account``."""
    from apps.partners.models import PartnerApplication

    table = connection.ops.quote_name(PartnerApplication._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT client_secret, previous_client_secret, "
            "previous_client_secret_expires_at "
            f"FROM {table} WHERE id = %s FOR KEY SHARE",
            [application_id],
        )
        row = cursor.fetchone()
    if row is None:
        return False
    current, previous, expires = row
    if matched == current:
        return True
    return (
        bool(previous)
        and matched == previous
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
        # Public clients are refused, with or without a secret (#75).
        return authenticated and _is_confidential(request.client)

    def client_authentication_required(
        self, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """Always: every issued grant authenticates the client with its
        secret, so a public client never gets a token by its client id
        alone (#75, owner decision 5)."""
        return True

    def authenticate_client_id(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """Never: no client is authenticated by its client id alone."""
        return False

    def validate_client_id(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """At authorize, a confidential Partner Application only: a public
        client is as unknown as a client id that does not exist (#75)."""
        loaded: bool = super().validate_client_id(client_id, request, *args, **kwargs)
        return loaded and _is_confidential(request.client)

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
        """Save the token, after checking the matched secret again (#118).

        Runs in ``save_bearer_token``'s transaction. A request whose client
        is not a Partner Application, or that matched no client secret
        (every issued grant authenticates with one, #75), gets
        ``ClientNotAuthenticated`` (401 ``invalid_client``) and nothing is
        stored. Otherwise the application row is read again ``FOR KEY
        SHARE`` (it waits for a rotation or revocation holding it ``FOR
        UPDATE``, not for other token saves), and the hash the request
        matched must still be the stored client secret, or the stored
        previous secret with its overlap not ended; otherwise
        ``PreviousSecretEnded`` (401 ``invalid_client``) and nothing is
        stored. A revocation that comes later waits for this commit and
        then ends the token.
        """
        matched = getattr(request, _MATCHED_HASH, None)
        application = _application(request.client)
        if application is None or matched is None:
            raise ClientNotAuthenticated(request=request)
        if not _still_matches(application.pk, matched):
            raise PreviousSecretEnded(request=request)
        return super()._save_bearer_token(token, request, *args, **kwargs)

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
        if grant_type in _PLAYER_GRANTS:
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
        held: linking scopes for an authorization request (#75), the Scope
        Set's otherwise."""
        requested = list(scopes or [])
        if not requested or len(set(requested)) != len(requested):
            return False
        application = _application(client if client is not None else request.client)
        held = (
            linking_scopes_for(application)
            if _for_player(request)
            else scopes_for(application)
        )
        return all(scope in held for scope in requested)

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
        active Account, and scopes, each named once, that are linking
        scopes the application holds now."""
        if not super().validate_code(client_id, code, client, request, *args, **kwargs):
            return False
        grant = (
            get_grant_model()
            .objects.select_related("user")
            .filter(code=code, application=client)
            .first()
        )
        if grant is None:
            return False
        if grant.code_challenge_method != _PKCE_METHOD or not grant.code_challenge:
            return False
        if grant.user is None or not grant.user.is_active:
            return False
        scopes = grant.scope.split()
        held = linking_scopes_for(_application(client))
        return (
            bool(scopes)
            and len(set(scopes)) == len(scopes)
            and all(scope in held for scope in scopes)
        )

    def validate_refresh_token(
        self,
        refresh_token: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        """django-oauth-toolkit's check (rotation and reuse detection
        included), and an Account that is still active (#75)."""
        valid: bool = super().validate_refresh_token(
            refresh_token, client, request, *args, **kwargs
        )
        if not valid:
            return False
        account = getattr(request, "user", None)
        return account is None or bool(account.is_active)

    def get_default_scopes(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> list[str]:
        return []

    def get_original_scopes(
        self, refresh_token: str, request: Any, *args: Any, **kwargs: Any
    ) -> list[str]:
        """The refreshed token's scopes that the application still holds:
        the linking scopes for a player's token (#75), the Scope Set's
        otherwise.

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
