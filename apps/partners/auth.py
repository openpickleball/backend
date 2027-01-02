"""OAuth2 bearer authentication for partner operations (issue #27, ADR 0067).

``PartnerAuth(scopes=[...])`` is django-oauth-toolkit's ninja auth class
(``HttpOAuth2``, decision Q2) with OPEN's checks added. Pass it as an
operation's or router's ``auth``. It accepts a request only when:

- the access token is in the ``Authorization: Bearer`` header (never the
  query string or the body),
- django-oauth-toolkit finds the token and it has not expired (a revoked
  token is deleted, so it is not found),
- the token belongs to a Partner Application, and that application is
  approved and neither suspended nor revoked, and not marked
  ``is_sandbox`` outside a sandbox deployment
  (``PartnerApplication.is_approved``, #29, #74),
- the token's Account, when it has one, is active, and its application is
  still a confidential client (#75) and not an AI assistant (#942): a
  player's token of an assistant reaches no partner operation, whatever
  its scopes (ADR 0159), and
- the token holds every scope the operation declares, and its application
  still holds each of them, so a token issued before the application lost
  a scope reaches nothing it lost. For a token without an Account (client
  credentials, #28) that is the Scope Set
  (``apps.partners.scopes.scopes_for``); for a token issued for a player
  (Log in with OPEN, #75) it is what the application may hold for one
  (``apps.partners.scopes.linking_scopes_for``), so a player token never
  reaches a write or webhook scope, and stops at once when the linking
  approval is withdrawn.
The scopes are ``apps.partners.scopes.Scope`` names. An operation must
declare at least one, and a name that is not a ``Scope`` is refused when
the operation is defined, so no operation is reachable with a token for
want of a scope. A scope on a token that no operation declares grants
nothing.

On success ``request.auth`` is the access token, with its ``application``
loaded (``partner_application(request)`` returns it), and ``request.user``
is the token's Account, or ``AnonymousUser`` for a token with none.

Refusals (``config/api_errors.py``), each with fixed text and never the
token:

- no bearer token: 401 ``unauthorized``, ``WWW-Authenticate: Bearer
  realm="OPEN"``;
- a token that fails any check but the scope check: the same 401, with
  ``error="invalid_token"`` in the header, whatever the reason;
- a valid token without a declared scope, or whose application no
  longer holds one (its Scope Set, or for a player's token its linking
  scopes): 403 ``insufficient_scope``,
  with ``error="insufficient_scope"`` and the operation's scopes in the
  header (RFC 6750, section 3.1);
- a query string oauthlib cannot parse: 400 ``bad_request``;
- on an operation about the token's player (#75), a token without an
  Account (client credentials, ``token_account``) or whose Account has
  no Player OPEN shares with partners: 403 ``player_token_required``
  (``PlayerTokenRequired``), one answer whatever the reason, never an
  age. The operation raises it, not ``PartnerAuth``.

The declared scopes are all required. ``PartnerAuth(any_of=[[a], [b]])``
instead accepts a token that holds every scope of at least one
alternative (#231, ADR 0118), with every other check the same; its 403
names every scope of every alternative, and the OpenAPI document lists
one security requirement per alternative. A request with no bearer token
returns None, and so does an invalid token, so ``PartnerAuth`` can share
an auth list with ``config.auth.account_auth`` and the other methods
still get their turn. The challenge is left on the request and added only
to the 401 that ninja raises when every method in the list refused. A
missing scope raises at once, which ends the list: put ``PartnerAuth``
last, after ``account_auth``, so a signed-in session is tried first, and
never list two ``PartnerAuth`` to mean "either scope": use ``any_of``.

Pass ``throttle=config.throttling.partner_throttle`` with it, which
counts per Partner Application (#119). Never pass
``config.throttling.account_throttle``: that throttle keys on
``request.auth.pk``, which here is the token's.
"""

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, cast

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from ninja.errors import HttpError
from oauth2_provider.contrib.ninja.security import HttpOAuth2
from oauth2_provider.oauth2_backends import get_oauthlib_core

from apps.partners.scopes import Scope, linking_scopes_for, scopes_for
from config import security_counts
from config.security_counts import Kind

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.partners.models import PartnerApplication

REALM = "OPEN"
INSUFFICIENT_SCOPE_STATUS = 403
INSUFFICIENT_SCOPE_MESSAGE = (
    "The access token does not have the scope this operation needs."
)
BAD_REQUEST_MESSAGE = "The request is not valid."

# oauthlib's text for a query string it cannot parse.
_MALFORMED_QUERY = "Invalid hex encoding in query string."

# Where PartnerAuth leaves its challenge for the 401 handler.
_CHALLENGE_ATTRIBUTE = "open_bearer_challenge"
# Set on a request that an AI assistant's API token signed in (#946).
_ASSISTANT_ATTRIBUTE = "open_assistant_request"


def mark_assistant_request(request: HttpRequest) -> None:
    """Note that an API token signed ``request`` in, not the app's session.
    Only ``apps.partners.assistant_auth`` calls it."""
    setattr(request, _ASSISTANT_ATTRIBUTE, True)


def is_assistant_request(request: HttpRequest) -> bool:
    """Whether an AI assistant's API token signed ``request`` in (#946)."""
    return getattr(request, _ASSISTANT_ATTRIBUTE, False) is True


def bearer_challenge(error: str | None = None, scopes: Iterable[str] = ()) -> str:
    """A ``WWW-Authenticate`` value for the Bearer scheme (RFC 6750).

    Only fixed values go in it: the realm, an RFC 6750 error code, and
    scope names an operation declares.
    """
    params = [f'realm="{REALM}"']
    if error is not None:
        params.append(f'error="{error}"')
    scope = " ".join(scopes)
    if scope:
        params.append(f'scope="{scope}"')
    return "Bearer " + ", ".join(params)


def challenge_for(request: HttpRequest) -> str | None:
    """The challenge ``PartnerAuth`` left on a request it refused, if any."""
    challenge: str | None = getattr(request, _CHALLENGE_ATTRIBUTE, None)
    return challenge


class InsufficientScope(HttpError):
    """A valid token without a scope the operation declares (403).

    Fixed text. ``challenge`` names the operation's scopes, never the
    token's.
    """

    def __init__(self, scopes: Iterable[str]) -> None:
        super().__init__(INSUFFICIENT_SCOPE_STATUS, INSUFFICIENT_SCOPE_MESSAGE)
        self.challenge = bearer_challenge("insufficient_scope", scopes)


PLAYER_TOKEN_REQUIRED_MESSAGE = (
    "This operation needs an access token a player issued to your"  # noqa: S105 - an error message
    " application through Log in with OPEN."
)


class PlayerTokenRequired(Exception):
    """403 ``player_token_required``: the token has no player this
    operation can name, or (the player's own link, #77) the player removed
    the application while the request ran. Fixed text: never which of
    these (no Account, no Player, a Player OPEN does not share with
    partners, or a removed app), and never an age."""

    def __init__(self) -> None:
        super().__init__(PLAYER_TOKEN_REQUIRED_MESSAGE)


def _declared_scopes(scopes: Iterable[Scope | str]) -> tuple[Scope, ...]:
    """``scopes`` as ``Scope`` members, or ImproperlyConfigured.

    Fails closed when the operation is defined: an empty list would let
    any valid token in, and a misspelled name would match no token, or a
    token that a later scope list happened to give that name.
    """
    declared: list[Scope] = []
    for scope in scopes:
        try:
            declared.append(Scope(scope))
        except ValueError:
            raise ImproperlyConfigured(
                f"PartnerAuth scope {scope!r} is not an apps.partners.scopes.Scope."
            ) from None
    if not declared:
        raise ImproperlyConfigured("PartnerAuth needs at least one scope.")
    return tuple(dict.fromkeys(declared))


def _bearer_token(request: HttpRequest) -> str | None:
    """The token in the ``Authorization`` header, or None without one.

    None when the header is absent or names another scheme. A Bearer
    header with nothing usable after the scheme gives "" (an invalid
    token, not a missing one).
    """
    value = request.headers.get("Authorization")
    if not value:
        return None
    parts = value.split(None, 1)
    if not parts or parts[0].lower() != "bearer":
        return None
    return parts[1].strip() if len(parts) > 1 else ""


class PartnerAuth(HttpOAuth2):
    """A Partner Application's access token, with every declared scope.

    The OpenAPI security scheme is named ``PartnerAuth`` (HTTP bearer), and
    each operation's security requirement lists its scopes
    (``config.api``). It stays ``http`` bearer rather than ``oauth2``
    flows: oasdiff reports a scheme type change as breaking for the
    partner contract (ADR 0129), so the description says how to get a
    token instead.
    """

    openapi_description = (
        "An OAuth 2.0 access token issued to an approved Partner Application, "
        "sent as `Authorization: Bearer <token>`. Get one with POST "
        "/oauth/token/: the `client_credentials` grant with your client ID, "
        "client secret, and the `scope` you need, or, for Log in with OPEN, the "
        "authorization code grant with PKCE from /oauth/authorize/. Each "
        "operation lists the scopes its token must hold. On the API reference "
        "page (/api/v1/docs), choose Authorize and paste only the token; the "
        "page keeps it in memory, never in storage. Step by step: "
        "https://partner.openpb.org/guides/integration/#2-get-an-access-token"
    )

    def __init__(
        self,
        *,
        scopes: Iterable[Scope | str] | None = None,
        any_of: Iterable[Iterable[Scope | str]] | None = None,
    ) -> None:
        if scopes is None and any_of is None:
            raise ImproperlyConfigured("PartnerAuth needs scopes or any_of.")
        if scopes is not None and any_of is not None:
            raise ImproperlyConfigured("PartnerAuth takes scopes or any_of, not both.")
        if scopes is not None:
            alternatives: tuple[tuple[Scope, ...], ...] = (_declared_scopes(scopes),)
        else:
            assert any_of is not None  # noqa: S101 - for mypy: both None was refused above
            alternatives = tuple(_declared_scopes(each) for each in any_of)
            if not alternatives:
                raise ImproperlyConfigured("PartnerAuth needs at least one scope.")
        declared = tuple(
            dict.fromkeys(scope for each in alternatives for scope in each)
        )
        super().__init__(scopes=[str(scope) for scope in declared])
        # Every scope any alternative names, for the 403's challenge.
        self.declared_scopes = declared
        # A token passes with every scope of at least one of these.
        self.alternatives = alternatives

    def __call__(self, request: HttpRequest) -> Any | None:
        token = _bearer_token(request)
        if token is None:
            # No token is no refused token, so it is not counted.
            self._challenge(request, None)
            return None
        if not token:
            return self._refuse(request, "invalid_token")
        try:
            # No scopes here: the scope check is OPEN's, so a valid token
            # without the scope gets 403, not the 401 of an invalid one.
            valid, oauth_request = get_oauthlib_core().verify_request(
                request, scopes=[]
            )
        except ValueError as error:
            # A malformed query string, which django-oauth-toolkit parses
            # with the request URI: a 400, as its own class answers.
            if str(error) != _MALFORMED_QUERY:
                raise
            raise HttpError(400, BAD_REQUEST_MESSAGE) from None
        if not valid:
            return self._refuse(request, "invalid_token")
        return self.authenticate(request, oauth_request.access_token)

    def authenticate(self, request: HttpRequest, access_token: Any) -> Any | None:
        """The token, when its application, Account, and scopes pass."""
        application = access_token.application
        if application is None or not application.is_approved:
            return self._refuse(request, "not_approved")
        account = access_token.user
        if account is not None and (
            not account.is_active
            or application.client_type != application.CLIENT_CONFIDENTIAL
            # Public too, but the rule is its own (#942, ADR 0159).
            or application.is_assistant
        ):
            return self._refuse(request, "account_or_client")
        # The token's scopes, capped by what the application holds now: the
        # ``linking_scopes_for`` for a player's token, the Scope Set otherwise.
        held = (
            scopes_for(application)
            if account is None
            else linking_scopes_for(application)
        )
        granted = set(access_token.scope.split()) & held
        if not any(
            {str(scope) for scope in alternative} <= granted
            for alternative in self.alternatives
        ):
            security_counts.note(Kind.PARTNER_TOKENS, "insufficient_scope")
            raise InsufficientScope(self.scopes)
        request.user = account if account is not None else AnonymousUser()
        return access_token

    @staticmethod
    def _refuse(request: HttpRequest, reason: str) -> None:
        """Refuse a token. Only the count for staff knows the reason (#816):
        the answer is the same for each."""
        security_counts.note(Kind.PARTNER_TOKENS, reason)
        PartnerAuth._challenge(request, "invalid_token")

    @staticmethod
    def _challenge(request: HttpRequest, error: str | None) -> None:
        setattr(request, _CHALLENGE_ATTRIBUTE, bearer_challenge(error))


def token_account(request: HttpRequest) -> "_User":
    """The Account a request's ``PartnerAuth`` token was issued for, or
    ``PlayerTokenRequired`` for a token without one (client
    credentials)."""
    account = request.auth.user  # type: ignore[attr-defined]
    if account is None:
        raise PlayerTokenRequired
    return cast("_User", account)


def partner_application(request: HttpRequest) -> "PartnerApplication":
    """The Partner Application behind a request ``PartnerAuth`` accepted."""
    application: PartnerApplication = request.auth.application  # type: ignore[attr-defined]
    return application
