"""``POST /oauth/exchange/``: OPEN's own MCP server trades a player's token
for an API token (issue #945, ADR 0159, ADR 0189). The rules for the token
are in ``apps.partners.token_exchange``. Security-sensitive (hard rule 8).

The request is RFC 8693's: a form with ``grant_type``, ``subject_token``,
and ``subject_token_type``, once each, and nothing else. In order:

1. **The server.** HTTP Basic with the client id ``open-mcp`` and the
   server's secret. Without it, every request gets the same 401, before
   anything reads the body: a stranger learns nothing about a player's
   token. These count by client IP, in a limit of their own. A right secret
   never reads or spends that limit, so a stranger cannot stop the server.
2. **The form.** Anything unusual is 400 ``malformed_request``. No
   parameter asks for a longer life, another scope, or another audience.
3. **The player's token.** A bad one is 400 ``invalid_subject_token``,
   whatever is wrong with it. These are counted for the alert, except one
   that only expired, as each player's does every hour. They are never
   limited: one shared limit would let a stranger who sends junk to the MCP
   server lock players out. The MCP server limits failures by source.
4. **The player's limit**, one for all of the player's assistants. Only a
   good token counts, a held one too.
5. **Holds.** 403 ``interaction_required``, with a sentence for the player.

``reason`` names the failure, and never ``code``, in a 429 too: all staff may
see the codes of this path on the Operations pages
(``config.request_counters``), and refused tokens are for superusers (#816). A database or Valkey that
fails gives a 5xx, never an answer about the token.
"""

import base64
import binascii
import math
from typing import Any, Final
from urllib.parse import parse_qsl

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from apps.partners.models import McpServerSecret
from apps.partners.scopes import Scope
from apps.partners.token_exchange import (
    BadPlayerToken,
    BadServerSecret,
    ExpiredPlayerToken,
    Held,
    HoldReason,
    exchange,
    live_secret,
)
from config import security_counts
from config.security_counts import Kind
from config.throttling import (
    DAY,
    MINUTE,
    FixedWindowThrottle,
    Windows,
    client_ip_bucket,
)

SERVER_CLIENT_ID: Final = "open-mcp"
EXCHANGE_GRANT: Final = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE: Final = "urn:ietf:params:oauth:token-type:access_token"  # noqa: S105 - a type's name
_FORM: Final = "application/x-www-form-urlencoded"
_PARAMETERS: Final = ("grant_type", "subject_token", "subject_token_type")
_ACCOUNT_ATTRIBUTE: Final = "open_exchange_account"


class TokenExchangeClientThrottle(FixedWindowThrottle):
    """Requests without the server's secret, by client IP. The rates are the
    other OAuth endpoints', the counts its own."""

    def bucket(self, request: HttpRequest) -> str | None:
        return client_ip_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.OAUTH_TOKEN_THROTTLE_PER_DAY, DAY),
        )


class TokenExchangeThrottle(FixedWindowThrottle):
    """Good tokens, by the player's Account."""

    def bucket(self, request: HttpRequest) -> str | None:
        return str(getattr(request, _ACCOUNT_ATTRIBUTE))

    def limits(self) -> Windows:
        return (
            ("minute", settings.TOKEN_EXCHANGE_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.TOKEN_EXCHANGE_THROTTLE_PER_DAY, DAY),
        )


client_throttle = TokenExchangeClientThrottle("token_exchange_client")
player_throttle = TokenExchangeThrottle("token_exchange")


class _OverLimit(Exception):
    """The player's limit is used up."""


def _hold_text(reason: HoldReason) -> str:
    """What the server may show the player."""
    todo = (
        "set up two-factor authentication"
        if reason is HoldReason.MFA
        else "accept the new Terms of Service or Privacy Policy"
    )
    return f"Open OPEN at {settings.FRONTEND_URL} and {todo}. Then try again."


def _refused(error: str, reason: str, status: int = 400) -> HttpResponse:
    return JsonResponse({"error": error, "reason": reason}, status=status)


def _over_limit(wait: float | None) -> HttpResponse:
    response = _refused("temporarily_unavailable", "throttled", status=429)
    response["Retry-After"] = str(max(1, math.ceil(wait or 1)))
    return response


def _malformed() -> HttpResponse:
    security_counts.note(Kind.TOKEN_EXCHANGES, "invalid_request")
    return _refused("invalid_request", "malformed_request")


def _not_the_server(request: HttpRequest) -> HttpResponse:
    """The one answer to a request without a working secret of the server."""
    if not client_throttle.allow_request(request):
        return _over_limit(client_throttle.wait())
    security_counts.note(Kind.EXCHANGE_CALLERS)
    response = _refused("invalid_client", "invalid_client", status=401)
    response["WWW-Authenticate"] = 'Basic realm="OPEN"'
    return response


def _server_secret(request: HttpRequest) -> McpServerSecret | None:
    """The working secret in the ``Authorization`` header, or None."""
    scheme, _, encoded = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        pair = base64.b64decode(encoded.strip(), validate=True).decode("ascii")
    except (binascii.Error, ValueError):
        return None
    client_id, _, raw = pair.partition(":")
    return live_secret(raw) if client_id == SERVER_CLIENT_ID else None


def _form(request: HttpRequest) -> dict[str, str] | None:
    """The three parameters, or None for a request that is anything else.

    Not ``request.POST``, which takes a multipart body, and lets the last of
    a repeated parameter win.
    """
    if request.META.get("QUERY_STRING") or request.content_type != _FORM:
        return None
    params = request.content_params or {}
    others = {name: value.lower() for name, value in params.items()}
    if others not in ({}, {"charset": "utf-8"}):
        return None
    try:
        pairs = parse_qsl(
            request.body.decode("ascii"),
            keep_blank_values=True,
            strict_parsing=True,
            errors="strict",
            max_num_fields=len(_PARAMETERS),
        )
    except ValueError:
        return None
    if sorted(name for name, _ in pairs) != sorted(_PARAMETERS):
        return None
    return dict(pairs)


# A server calls it, with no cookie: no CSRF token and no signed-in Account.
@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(login_not_required, name="dispatch")
class TokenExchangeView(View):
    """The exchange endpoint. See the top of this module."""

    http_method_names = ["post"]  # noqa: RUF012

    def dispatch(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponseBase:
        response = super().dispatch(request, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        response["Pragma"] = "no-cache"
        return response

    def http_method_not_allowed(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:
        response = _refused("invalid_request", "method_not_allowed", status=405)
        response["Allow"] = "POST"
        return response

    def post(self, request: HttpRequest) -> HttpResponse:
        secret = _server_secret(request)
        if secret is None:
            return _not_the_server(request)
        form = _form(request)
        if form is None:
            return _malformed()
        if form["grant_type"] != EXCHANGE_GRANT:
            security_counts.note(Kind.TOKEN_EXCHANGES, "unsupported_grant_type")
            return _refused("unsupported_grant_type", "unsupported_grant_type")
        if form["subject_token_type"] != ACCESS_TOKEN_TYPE:
            return _malformed()

        def count(account_id: int) -> None:
            setattr(request, _ACCOUNT_ATTRIBUTE, account_id)
            if not player_throttle.allow_request(request):
                raise _OverLimit

        try:
            exchanged = exchange(form["subject_token"], secret, count)
        except BadServerSecret:
            return _not_the_server(request)
        except BadPlayerToken as bad:
            # The answer never tells the two apart.
            if not isinstance(bad, ExpiredPlayerToken):
                security_counts.note(Kind.TOKEN_EXCHANGES, "invalid_subject_token")
            return _refused("invalid_request", "invalid_subject_token")
        except _OverLimit:
            return _over_limit(player_throttle.wait())
        except Held as held:
            return JsonResponse(
                {
                    "error": "interaction_required",
                    "reason": held.reason.value,
                    "error_description": _hold_text(held.reason),
                },
                status=403,
            )
        return JsonResponse(
            {
                "access_token": exchanged.access_token,
                "issued_token_type": ACCESS_TOKEN_TYPE,
                "token_type": "Bearer",
                "expires_in": exchanged.expires_in,
                "scope": Scope.PLAYERS_READ.value,
            }
        )
