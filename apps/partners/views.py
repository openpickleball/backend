"""OPEN's token and revoke views, under ``/oauth/`` (issue #28, ADR 0068).

They are django-oauth-toolkit's views, with OPEN's rules for the token
endpoint in ``apps.partners.oauth``, and one throttle.

The throttle (``OAuthEndpointThrottle``) counts every request to either
view against one budget per client IP (``config.throttling.
client_ip_bucket``, so the ``CLIENT_IP_HEADER`` rules apply), with a
minute and a day window from ``OAUTH_TOKEN_THROTTLE_PER_MINUTE`` and
``OAUTH_TOKEN_THROTTLE_PER_DAY``, read on each request. It counts in
``dispatch``, before anything reads the body or checks the client, so a
refused request counts too. Past a limit the answer is a 429 with OPEN's
``ErrorResponse`` body (as the body limit's 413 on these paths is), a
``Retry-After`` in whole seconds, and ``Cache-Control: no-store``.

django-oauth-toolkit answers a device code token request itself, looking
up the device code before any client authentication (and failing with a
500 when the code is missing). The device grant is not issued, so the
token view sends such a request through oauthlib like every other grant:
the client authenticates, then the grant type is refused.
"""

import math
from typing import Any, Final

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from oauth2_provider.views import RevokeTokenView as BaseRevokeTokenView
from oauth2_provider.views import TokenView as BaseTokenView

from apps.partners import oauth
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
    """Per client IP limits for the token and revoke endpoints together."""

    def bucket(self, request: HttpRequest) -> str | None:
        return client_ip_bucket(request)

    def limits(self) -> Windows:
        return (
            ("minute", settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE, MINUTE),
            ("day", settings.OAUTH_TOKEN_THROTTLE_PER_DAY, DAY),
        )


# One instance, so both views share the budget.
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

    def dispatch(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponseBase:
        if not oauth_endpoint_throttle.allow_request(request):
            return _throttled(oauth_endpoint_throttle.wait())
        response: HttpResponseBase = super().dispatch(  # type: ignore[misc]
            request, *args, **kwargs
        )
        return response


# The subclasses override dispatch, so django-oauth-toolkit's csrf_exempt
# and login_not_required on its views' dispatch must be applied again.
@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(login_not_required, name="dispatch")
class TokenView(_Throttled, BaseTokenView):
    """The token endpoint, ``/oauth/token/``."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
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
class RevokeTokenView(_Throttled, BaseRevokeTokenView):
    """The revoke endpoint, ``/oauth/revoke_token/``."""
