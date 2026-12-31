"""The django-oauth-toolkit views OPEN serves, under ``/oauth/``.

The token and revoke endpoints, OPEN's versions of them
(``apps.partners.views``): client credentials, with scopes from the
application's Scope Set (#28), and the Log in with OPEN code and refresh
grants (#75), the only ones an AI assistant gets (#942). The
authorize endpoint is OPEN's own view for Log in with OPEN
(``AuthorizeView``), not DOT's. DOT's application management,
introspection, device, OpenID Connect, and registration views are left
out, so their paths return 404.
"""

from django.urls import URLPattern, path

from apps.partners.views import AuthorizeView, RevokeTokenView, TokenView

app_name = "oauth2_provider"

urlpatterns: list[URLPattern] = [
    path("authorize/", AuthorizeView.as_view(), name="authorize"),
    path("token/", TokenView.as_view(), name="token"),
    path("revoke_token/", RevokeTokenView.as_view(), name="revoke-token"),
]
