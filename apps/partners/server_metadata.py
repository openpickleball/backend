"""OPEN's OAuth server metadata (RFC 8414, issue #947, ADR 0190), at
/.well-known/oauth-authorization-server.

An AI assistant reads it to learn where a player signs in and what OPEN
accepts. It describes AI assistants only, its one audience: what a platform
may also do, such as sending a client secret, is refused from an assistant,
and a client may pick any value a list here holds. So every list names
only what OPEN accepts from an assistant, and the tests drive the real
endpoints to check it.

``issuer`` is ``linking.issuer``, the same value the sign-in answers carry
as ``iss``: a client compares the two and refuses a sign-in when they
differ. A player signs in on the web app's origin only (``FRONTEND_URL``),
so the document is served there and is a 404 on any other host, port, or
spelling of it. No ``Host`` header can change what it says.

This is OPEN's own view, not django-oauth-toolkit's, which would name every
scope, client secrets, client credentials, and no metadata documents.
``config/urls.py`` mounts it, outside the ``oauth2_provider`` namespace:
the toolkit takes ``iss`` from its own route for this document when there
is one.

No CORS header, like the token endpoint. The document is not part of the
API, so it is not in the OpenAPI document.
"""

from django.conf import settings
from django.http import Http404, HttpRequest, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_safe

from apps.partners import linking
from apps.partners.models import LINK_REQUEST_PKCE_METHOD
from apps.partners.oauth import PLAYER_GRANTS
from apps.partners.scopes import ASSISTANT_SCOPES


def _metadata(issuer: str) -> dict[str, str | bool | list[str]]:
    """The document for ``issuer``. Lists whose RFC 8414 default is
    something OPEN refuses (``implicit``, ``fragment``, and
    ``client_secret_basic``, twice) are always written out."""
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}{reverse('oauth2_provider:authorize')}",
        "token_endpoint": f"{issuer}{reverse('oauth2_provider:token')}",
        # An assistant ends its own tokens here, with no secret (#944).
        "revocation_endpoint": f"{issuer}{reverse('oauth2_provider:revoke-token')}",
        "scopes_supported": sorted(ASSISTANT_SCOPES),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": sorted(PLAYER_GRANTS),
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": [LINK_REQUEST_PKCE_METHOD],
        # Only addresses a moderator reviewed (ADR 0188).
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }


@require_safe
def oauth_server_metadata(request: HttpRequest) -> JsonResponse:
    """Serve the document (GET and HEAD only), on the origin players sign
    in on and nowhere else."""
    issuer = linking.issuer(request)
    if issuer != settings.FRONTEND_URL:
        raise Http404
    return JsonResponse(_metadata(issuer), headers={"Cache-Control": "no-store"})
