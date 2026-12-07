"""The django-oauth-toolkit views OPEN serves, under ``/oauth/``.

Only the token and revoke endpoints, OPEN's versions of them
(``apps.partners.views``): partners use client credentials, with scopes
from their application's Scope Set (#28). DOT's authorize, application
management, introspection, device, OpenID Connect, and registration
views are left out, so their paths return 404.
"""

from django.urls import URLPattern, path

from apps.partners.views import AuthorizeView, RevokeTokenView, TokenView

app_name = "oauth2_provider"

urlpatterns: list[URLPattern] = [
    path("authorize/", AuthorizeView.as_view(), name="authorize"),
    path("token/", TokenView.as_view(), name="token"),
    path("revoke_token/", RevokeTokenView.as_view(), name="revoke-token"),
]
