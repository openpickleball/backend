"""The django-oauth-toolkit views OPEN serves, under ``/oauth/``.

The token and revoke endpoints, OPEN's versions of them
(``apps.partners.views``): client credentials, with scopes from the
application's Scope Set (#28), and the Log in with OPEN code and refresh
grants (#75), the only ones an AI assistant gets (#942). The
authorize endpoint is OPEN's own view for Log in with OPEN
(``AuthorizeView``), not DOT's, and so is the token exchange of OPEN's MCP
server (``apps.partners.exchange_view``, #945). DOT's application management,
introspection, device, OpenID Connect, and registration views are left
out, so their paths return 404.

The server metadata document (#947) is OPEN's own view at the site's root,
in ``config/urls.py``. Never add a route named ``oauth-server-metadata``
here: DOT would then take the ``iss`` of every sign-in answer from it.
"""

from django.urls import URLPattern, path

from apps.partners.exchange_view import TokenExchangeView
from apps.partners.views import AuthorizeView, RevokeTokenView, TokenView

app_name = "oauth2_provider"

urlpatterns: list[URLPattern] = [
    path("authorize/", AuthorizeView.as_view(), name="authorize"),
    path("token/", TokenView.as_view(), name="token"),
    path("revoke_token/", RevokeTokenView.as_view(), name="revoke-token"),
    path("exchange/", TokenExchangeView.as_view(), name="exchange"),
]
