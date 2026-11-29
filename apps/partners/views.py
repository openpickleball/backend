"""OPEN's token and revoke views, under ``/oauth/`` (issue #28, ADR 0068).

They are django-oauth-toolkit's views, with OPEN's rules for the token
endpoint in ``apps.partners.oauth``.

django-oauth-toolkit answers a device code token request itself, looking
up the device code before any client authentication (and failing with a
500 when the code is missing). The device grant is not issued, so the
token view sends such a request through oauthlib like every other grant:
the client authenticates, then the grant type is refused.
"""

from typing import Any

from django.http import HttpRequest, HttpResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from oauth2_provider.views import RevokeTokenView as BaseRevokeTokenView
from oauth2_provider.views import TokenView as BaseTokenView

from apps.partners import oauth

DEVICE_CODE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


@method_decorator(csrf_exempt, name="dispatch")
class TokenView(BaseTokenView):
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
class RevokeTokenView(BaseRevokeTokenView):
    """The revoke endpoint, ``/oauth/revoke_token/``."""
