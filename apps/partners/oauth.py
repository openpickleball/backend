"""OPEN's rules for the token endpoint (issue #28, ADR 0068).

Settings name these classes in ``OAUTH2_PROVIDER``
(``SCOPES_BACKEND_CLASS`` and ``OAUTH2_VALIDATOR_CLASS``), so
django-oauth-toolkit applies them at ``/oauth/token/``:

- Only the grant types in ``ISSUED_GRANT_TYPES`` are issued, today only
  client credentials. Any other grant is refused before
  django-oauth-toolkit's own check, whatever grant type the application
  is registered for, and the password grant never checks an Account's
  password. #75 adds the authorization code and refresh token grants.
- Only an approved Partner Application gets a token: an unapproved,
  suspended, or revoked one (``is_approved``, #29) gets 400
  ``unauthorized_client``.
- A token request must name its scopes, none of them twice, and every
  one must be in the application's Scope Set (``apps.partners.scopes.scopes_for``), or it
  gets 400 ``invalid_scope``. No scope is given by default.
- A refreshed token keeps only the original scopes the application still
  holds. When it holds none of them, or the refresh names a scope twice,
  it gets 400 ``invalid_scope`` and nothing is issued or rotated:
  oauthlib's refresh grant never calls ``validate_scopes``.

- After the owner rotates the client secret (#118,
  ``apps.partners.secrets``), the previous secret also authenticates the
  application until its overlap ends: only as a hash
  (``PartnerApplication.previous_secret_matches``), never as plain text,
  never when blank. Neither secret is ever logged.

``PartnerAuth`` checks the Scope Set again on every request, so a token
issued before a set narrowed reaches nothing the application lost.
"""

from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from django.utils import timezone
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.scopes import BaseScopes
from oauthlib.oauth2.rfc6749.errors import (  # type: ignore[import-untyped]
    InvalidScopeError,
)

from apps.partners.scopes import SCOPE_DESCRIPTIONS, scopes_for

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

# The grant types the token endpoint issues. Read on each request.
ISSUED_GRANT_TYPES = frozenset({"client_credentials"})

# The oauthlib request being authenticated, for ``_check_secret``, which
# django-oauth-toolkit calls with only the two secrets. Set only around
# ``authenticate_client``, so it never outlives one call.
_authenticating: ContextVar[Any] = ContextVar("partner_authenticating", default=None)


def _application(client: Any) -> "PartnerApplication | None":
    """``client`` when it is a Partner Application, else None."""
    from apps.partners.models import PartnerApplication

    return client if isinstance(client, PartnerApplication) else None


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
        return authenticated

    def _check_secret(self, provided_secret: Any, stored_secret: Any) -> bool:
        """True for the current secret, or, while its overlap lasts, the
        previous one of the application being authenticated (#118).

        The previous secret is tried only when ``stored_secret`` is the
        current secret of the application django-oauth-toolkit loaded for
        this request, so it never lets in another client.
        """
        if super()._check_secret(provided_secret, stored_secret):
            return True
        request = _authenticating.get()
        application = _application(getattr(request, "client", None))
        if application is None or stored_secret != application.client_secret:
            return False
        return application.previous_secret_matches(provided_secret, now=timezone.now())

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
        """True when at least one scope is named, none twice, and all are held."""
        requested = list(scopes or [])
        if not requested or len(set(requested)) != len(requested):
            return False
        held = scopes_for(
            _application(client if client is not None else request.client)
        )
        return all(scope in held for scope in requested)

    def get_default_scopes(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> list[str]:
        return []

    def get_original_scopes(
        self, refresh_token: str, request: Any, *args: Any, **kwargs: Any
    ) -> list[str]:
        """The refreshed token's scopes that the application still holds.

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
        held = scopes_for(_application(request.client))
        kept = [scope for scope in names if scope in held]
        if not kept:
            raise InvalidScopeError(request=request)
        return kept
