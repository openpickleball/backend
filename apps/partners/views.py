"""OPEN's views under ``/oauth/``: token and revoke (issue #28, ADR 0068)
and, for Log in with OPEN (#75, #76), authorize.

The token and revoke views are django-oauth-toolkit's, with OPEN's rules
for the token endpoint in ``apps.partners.oauth``. The authorize view is
OPEN's own (``AuthorizeView``, see its docstring), on the same rules
through oauthlib. All three share one throttle.

The throttle (``OAuthEndpointThrottle``) counts every request to these
views against one budget per client IP (``config.throttling.
client_ip_bucket``, so the ``CLIENT_IP_HEADER`` rules apply), with a
minute and a day window from ``OAUTH_TOKEN_THROTTLE_PER_MINUTE`` and
``OAUTH_TOKEN_THROTTLE_PER_DAY``, read on each request. It counts in
``dispatch``, before anything checks the client, so a refused request
counts too. The token endpoint reads the form first, to tell an AI
assistant's request. Past a limit the answer is a 429 with OPEN's
``ErrorResponse`` body (as the body limit's 413 on these paths is), a
``Retry-After`` in whole seconds, and ``Cache-Control: no-store``.

An AI assistant's token request is the one exception (#943,
``apps.partners.throttles``): one that holds a live code or refresh token
of that assistant is counted by player, and by IP address only once it has
failed. The assistant's own limit gives the same 429. A replay of a used
refresh token that ends a live family goes through past the IP address's
limit.

django-oauth-toolkit answers a device code token request itself, looking
up the device code before any client authentication (and failing with a
500 when the code is missing). The device grant is not issued, so the
token view sends such a request through oauthlib like every other grant:
the client authenticates, then the grant type is refused.
"""

import json
import math
from typing import Any, Final
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import BadRequest, SuspiciousOperation
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseRedirect,
    JsonResponse,
    UnreadablePostError,
)
from django.http.multipartparser import MultiPartParserError
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from oauth2_provider.oauth2_backends import get_oauthlib_core
from oauth2_provider.views import RevokeTokenView as BaseRevokeTokenView
from oauth2_provider.views import TokenView as BaseTokenView
from oauthlib.common import urldecode  # type: ignore[import-untyped]
from oauthlib.oauth2.rfc6749.errors import (  # type: ignore[import-untyped]
    FatalClientError,
    InvalidRequestError,
    OAuth2Error,
)

from apps.partners import linking, oauth
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ASSISTANT_RESOURCE, linking_scopes_for
from apps.partners.throttles import (
    AssistantLimitReached,
    assistant_player_throttle,
    ends_a_live_family,
    live_assistant_bucket,
    names_a_credential,
)
from config import security_counts
from config.auth import AgreementsRequired, MFARequired, require_mfa
from config.security_counts import Kind
from config.throttling import (
    DAY,
    MINUTE,
    FixedWindowThrottle,
    Windows,
    client_ip_bucket,
)

DEVICE_CODE_GRANT: Final = "urn:ietf:params:oauth:grant-type:device_code"
THROTTLED_MESSAGE: Final = "Too many requests."


class OAuthEndpointThrottle(FixedWindowThrottle):
    """Per client IP limits for the token, revoke, and authorize endpoints
    together."""

    def bucket(self, request: HttpRequest) -> str | None:
        return client_ip_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.OAUTH_TOKEN_THROTTLE_PER_DAY, DAY),
        )


# One instance, so the three views share the budget.
oauth_endpoint_throttle = OAuthEndpointThrottle("oauth")


def _throttled(wait: float | None) -> JsonResponse:
    response = JsonResponse(
        {"code": "throttled", "message": THROTTLED_MESSAGE, "errors": []},
        status=429,
    )
    response["Retry-After"] = str(max(1, math.ceil(wait or 1)))
    response["Cache-Control"] = "no-store"
    return response


class _Throttled:
    """Counts each request against ``oauth_endpoint_throttle`` first."""

    def over_limit(self, request: HttpRequest) -> JsonResponse | None:
        """Count ``request``. The 429 past the limit, else None."""
        if oauth_endpoint_throttle.allow_request(request):
            return None
        return _throttled(oauth_endpoint_throttle.wait())

    def dispatch(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponseBase:
        refused = self.over_limit(request)
        if refused is not None:
            return refused
        response: HttpResponseBase = super().dispatch(  # type: ignore[misc]
            request, *args, **kwargs
        )
        return response


def _query_is_readable(request: HttpRequest) -> bool:
    """Whether oauthlib can read the query, by its own rule on the address
    django-oauth-toolkit gives it. It raises ``ValueError``, not an OAuth
    error, for a percent escape that is not two hex digits."""
    core: Any = get_oauthlib_core()
    address = core._get_escaped_full_path(request)
    try:
        urldecode(urlsplit(address).query)
    except ValueError:
        return False
    return True


def _unreadable_query() -> HttpResponse:
    """What the token and revoke endpoints answer to any other query, for
    one that oauthlib cannot read."""
    error = InvalidRequestError(description="URL query parameters are not allowed")
    response = HttpResponse(
        error.json, status=error.status_code, content_type="application/json"
    )
    response["Cache-Control"] = "no-store"
    return response


def _count_refusal(response: HttpResponseBase) -> None:
    """Count a refused request to the token or the revoke endpoint by its
    OAuth error (#816). An answer without one, such as a 405, does not count."""
    try:
        error = json.loads(getattr(response, "content", b""))["error"]
    except (ValueError, KeyError, TypeError):
        return
    security_counts.note(Kind.PARTNER_TOKENS, str(error))


class _CountsRefusals:
    """Counts what the endpoint refuses. For the two that check a client.

    Also reads a multipart form as UTF-8, whatever charset it names: some
    charsets give text that oauthlib cannot encode, or cannot decode a form
    at all, and the request failed with a 500.
    """

    def dispatch(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponseBase:
        if request.content_type == "multipart/form-data":
            request.encoding = "utf-8"
        response: HttpResponseBase = super().dispatch(  # type: ignore[misc]
            request, *args, **kwargs
        )
        # A 429 is a limit, and its throttle has counted it.
        if response.status_code >= 400 and response.status_code != 429:
            _count_refusal(response)
        return response


# What reading a form raises when nobody can parse it.
_UNREADABLE: Final = (
    BadRequest,
    SuspiciousOperation,
    MultiPartParserError,
    UnreadablePostError,
)


class _AssistantThrottled(_Throttled):
    """``_Throttled`` for the token endpoint, where a request with a live
    code or refresh token of an AI assistant is counted by player instead
    (#943, ``apps.partners.throttles``).

    Whether it is live is decided here, before any count, from the same
    values django-oauth-toolkit reads: the form alone, and the last of a
    repeated parameter. Such a request that fails (a 4xx other than a 429)
    is then counted by IP address too. With no cache, it gets its 503
    before any query, like every other request.
    """

    def over_limit(self, request: HttpRequest) -> JsonResponse | None:
        try:
            bucket = self._assistant_bucket(request)
        except _UNREADABLE:
            refused = super().over_limit(request)
            if refused is not None:
                return refused
            # Fails as it always has. Django gives an empty form when a
            # broken one is read again, so the first error goes on.
            raise
        if bucket is None:
            refused = super().over_limit(request)
            if refused is not None and self._ends_a_live_family(request):
                return None
            return refused
        self._counted_by_player = True
        if assistant_player_throttle.allow_bucket(bucket):
            return None
        return _throttled(assistant_player_throttle.wait())

    def _assistant_bucket(self, request: HttpRequest) -> str | None:
        """The bucket of the assistant and player whose live code or token
        ``request`` holds, or None. oauthlib refuses a query here, so only
        the form is read."""
        if not self._is_form(request) or not names_a_credential(request.POST):
            return None
        oauth_endpoint_throttle.check_cache(request)
        return live_assistant_bucket(request.POST)

    def _ends_a_live_family(self, request: HttpRequest) -> bool:
        """Whether ``request`` is a replay that ends a live family, and sends
        no secret: with one, the client is refused first and the family goes
        on."""
        return (
            self._is_form(request)
            and "client_secret" not in request.POST
            and "HTTP_AUTHORIZATION" not in request.META
            and ends_a_live_family(request.POST)
        )

    @staticmethod
    def _is_form(request: HttpRequest) -> bool:
        return request.method == "POST" and not request.META.get("QUERY_STRING")

    def dispatch(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponseBase:
        # Django makes one view object per request.
        self._counted_by_player = False
        try:
            response = super().dispatch(request, *args, **kwargs)
        except AssistantLimitReached as limit:
            # Raised through the request's transaction, which rolled back.
            return _throttled(limit.wait)
        if (
            self._counted_by_player
            and 400 <= response.status_code < 500
            and response.status_code != 429
        ):
            oauth_endpoint_throttle.count_request(request)
        return response


# The subclasses override dispatch, so django-oauth-toolkit's csrf_exempt
# and login_not_required on its views' dispatch must be applied again.
@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(login_not_required, name="dispatch")
class TokenView(_CountsRefusals, _AssistantThrottled, BaseTokenView):
    """The token endpoint, ``/oauth/token/``.

    Each request runs in one transaction (the throttle counts before it),
    so the code row ``validate_code`` locks stays locked until the token
    is saved and the code deleted (#75).
    """

    def create_token_response(
        self, request: HttpRequest
    ) -> tuple[str | None, dict[str, str], str, int]:
        """Every answer is JSON (RFC 6749, section 5.2). django-oauth-toolkit
        names no content type for an error it raises itself."""
        url, headers, body, status = super().create_token_response(  # type: ignore[misc]
            request
        )
        return url, {"Content-Type": "application/json", **headers}, body, status

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not _query_is_readable(request):
            return _unreadable_query()
        with transaction.atomic():
            grant_type = request.POST.get("grant_type")
            if (
                grant_type == DEVICE_CODE_GRANT
                and grant_type not in oauth.ISSUED_GRANT_TYPES
            ):
                response: HttpResponse = self.authorization_flow_token_response(request)
                return response
            response = super().post(request, *args, **kwargs)
            return response


@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(login_not_required, name="dispatch")
class RevokeTokenView(_CountsRefusals, _Throttled, BaseRevokeTokenView):
    """The revoke endpoint, ``/oauth/revoke_token/``."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not _query_is_readable(request):
            return _unreadable_query()
        response: HttpResponse = super().post(request, *args, **kwargs)
        return response


# The query parameters of the PWA routes the authorize view sends the
# browser to (OAUTH_SIGN_IN_URL and OAUTH_CONSENT_URL in settings).
SIGN_IN_NEXT_PARAMETER: Final = "next"
CONSENT_REQUEST_PARAMETER: Final = "request"
# The fixed page for a request that cannot be sent back to the client.
REFUSED_PAGE: Final = (
    "<!DOCTYPE html>\n"
    '<html lang="en"><head><meta charset="utf-8">'
    "<title>Link request not valid</title></head>"
    "<body><p>This link request is not valid. Go back to the app you came "
    "from and try again.</p></body></html>\n"
)


def _refused() -> HttpResponse:
    return HttpResponse(
        REFUSED_PAGE, status=400, content_type="text/html; charset=utf-8"
    )


# GET only: csrf_exempt so that any other method gets its 405, not a CSRF
# refusal. The view changes nothing for a method it does not serve.
@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(login_not_required, name="dispatch")
class AuthorizeView(_Throttled, View):
    """The Log in with OPEN authorize step, ``/oauth/authorize/`` (#75).

    GET only. In order:

    1. oauthlib checks the request with OPEN's validator: a
       linking-approved client that is confidential or an AI assistant
       (``apps.partners.oauth``, #942), a redirect URI given and
       registered as that exact string, response type ``code``, a PKCE
       challenge, and only scopes it may hold for a player. An AI
       assistant also names OPEN's MCP server as its one ``resource``
       and sends a ``state`` (#943). A request
       that cannot be sent back gets a fixed 400 page and is never
       redirected: a query oauthlib cannot read; no or an unknown client; a public one that is not an
       approved assistant; a missing, repeated, or unregistered redirect
       URI; and any error for a client that may not link now
       (``linking_scopes_for`` is empty), whose redirect URIs no linking
       review has vetted. Any other error goes to the redirect URI with ``error``, the ``state``, and
       ``iss``.
    2. No ``grant_type`` parameter (it belongs to the token endpoint),
       the challenge method must be ``S256`` and the challenge its shape,
       and the ``state`` at most 500 characters with no control
       character (``invalid_request``).
    3. Only the browser session counts: no signed-in Account, or one that
       ``config.auth.require_mfa`` refuses (two-factor not passed, or
       required and not set up, or agreements to accept), goes to the
       PWA's sign-in route (``OAUTH_SIGN_IN_URL``) with ``next`` set to
       this path and query, relative.
    4. The request is stored (``apps.partners.linking``). When the
       Account's Link Consent for the application covers it (#76, ADR
       0116: every requested scope allowed since the current linking
       approval; never an AI assistant's, which asks every time), it is
       approved here through ``linking.
       approve_remembered_link_request``, which checks the consent again
       under the locks, runs the same Account and Player checks as the
       consent page, and records ``oauth_link.authorize``; the browser
       goes straight to the redirect URI with the code, or with
       oauthlib's error when the application changed so it refuses the
       request. Otherwise, or when that approval declines, the browser
       goes to the PWA's consent route (``OAUTH_CONSENT_URL``) with the
       handle in ``request``.

    Nothing is stored before step 4, and a code is issued here only for
    a remembered consent. Every answer has ``Cache-Control: no-store``
    and ``Referrer-Policy: no-referrer``.
    """

    http_method_names = ["get"]  # noqa: RUF012

    def dispatch(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponseBase:
        response = super().dispatch(request, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        response["Referrer-Policy"] = "no-referrer"
        return response

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not request.GET.get("redirect_uri") or not _query_is_readable(request):
            return _refused()
        core: Any = get_oauthlib_core()
        iss = linking.issuer(request)
        try:
            scopes, credentials = core.server.validate_authorization_request(
                core._get_escaped_full_path(request),
                http_method="GET",
                body="",
                headers=core.extract_headers(request),
            )
        except FatalClientError:
            return _refused()
        except OAuth2Error as error:
            if "grant_type" in request.GET:
                # The grant type parameter is refused first, whatever
                # else oauthlib found.
                refused = InvalidRequestError(state=error.state)
                refused.client_id = error.client_id
                refused.redirect_uri = error.redirect_uri
                error = refused
            return self._error(error, iss)

        redirect_uri: str = credentials["redirect_uri"]
        state: str | None = credentials.get("state")
        if (
            "grant_type" in request.GET
            or credentials.get("code_challenge_method") != "S256"
            or not linking.is_s256_challenge(credentials.get("code_challenge"))
            or not linking.is_state(state)
        ):
            return HttpResponseRedirect(
                linking.error_redirect(redirect_uri, "invalid_request", state, iss)
            )

        account = self._signed_in(request)
        if account is None:
            query = urlencode({SIGN_IN_NEXT_PARAMETER: request.get_full_path()})
            return HttpResponseRedirect(f"{settings.OAUTH_SIGN_IN_URL}?{query}")

        application = credentials["request"].client
        handle = linking.create_link_request(
            account=account,
            application=application,
            redirect_uri=redirect_uri,
            scopes=scopes,
            state=state or "",
            code_challenge=credentials["code_challenge"],
            # The validator checked that an assistant named it, and nothing
            # else. A platform's is ignored here.
            resource=ASSISTANT_RESOURCE if application.is_assistant else "",
        )
        if linking.consent_covers(account, application, scopes):
            remembered = linking.approve_remembered_link_request(
                request, account, handle
            )
            if remembered is not None:
                return HttpResponseRedirect(remembered)
        query = urlencode({CONSENT_REQUEST_PARAMETER: handle})
        return HttpResponseRedirect(f"{settings.OAUTH_CONSENT_URL}?{query}")

    def _error(self, error: Any, iss: str) -> HttpResponse:
        """oauthlib's error at the redirect URI, only for a client that may
        link now (``linking_scopes_for``: approved, linking-approved, and
        confidential, or public for an AI assistant) and a redirect URI registered as that exact string.
        Anything else gets the 400 page: any Account registers an
        application with any https redirect URI, so redirecting for one
        no linking review vetted would be an open redirect."""
        client_id = getattr(error, "client_id", None)
        redirect_uri = getattr(error, "redirect_uri", None)
        application = (
            PartnerApplication.objects.filter(client_id=client_id).first()
            if isinstance(client_id, str) and client_id
            else None
        )
        if (
            application is None
            or not linking_scopes_for(application)
            or not isinstance(redirect_uri, str)
            or not application.redirect_uri_registered(redirect_uri)
        ):
            return _refused()
        return HttpResponseRedirect(
            linking.redirect_with(redirect_uri, error.twotuples, iss)
        )

    def _signed_in(self, request: HttpRequest) -> Any | None:
        """The browser session's Account when it may go on, else None."""
        user = request.user
        if not user.is_authenticated or not user.is_active:
            return None
        account = getattr(user, "_wrapped", user)
        try:
            require_mfa(account, request.session)
        except (MFARequired, AgreementsRequired):
            return None
        return account
