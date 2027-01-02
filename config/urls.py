"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from apps.accounts.headless_views import headless_urlpatterns
from apps.accounts.social_urls import provider_callback_urlpatterns
from apps.partners.server_metadata import oauth_server_metadata
from config.api import api
from config.security_txt import security_txt

urlpatterns = [
    # A private path in production, admin/ only locally (#101).
    path(settings.ADMIN_URL, admin.site.urls),
    path("api/v1/", api.urls),
    # How to report a security problem (RFC 9116, #105). Its path is
    # SECURITY_TXT_PATH in settings, without the leading slash.
    path(".well-known/security.txt", security_txt, name="security_txt"),
    # What an AI assistant may do at /oauth/ (RFC 8414, #947, ADR 0190).
    # Never mount it in the oauth2_provider namespace: under the name
    # oauth-server-metadata there, django-oauth-toolkit would take the
    # ``iss`` of every sign-in answer from its path.
    path(
        ".well-known/oauth-authorization-server",
        oauth_server_metadata,
        name="oauth_server_metadata",
    ),
    # The rating card on the sites of an app the player linked (#717, ADR
    # 0149), and the first version, which shows no rating (#96, ADR 0140).
    path("embed/v1/", include("apps.embed.urls")),
    path("embed/v2/", include("apps.embed.urls_v2")),
    # Only OPEN's own views: authorize, token, and revoke, and the exchange of
    # its MCP server (apps/partners/urls.py).
    path("oauth/", include("apps.partners.urls")),
    # OPEN's replacements for some allauth headless views, at allauth's own
    # paths, so they must come first (apps/accounts/headless_views.py).
    path("_allauth/", include(headless_urlpatterns())),
    # Social login's provider callbacks only, for example
    # /_allauth/accounts/google/login/callback/ (#176, ADR 0151): never
    # allauth's per-provider login pages, allauth.urls, or
    # allauth.socialaccount.urls (apps/accounts/social_urls.py).
    path("_allauth/accounts/", include(provider_callback_urlpatterns())),
    # allauth's headless JSON API (sign-up, login, email verification,
    # password reset) for the browser and app clients, and its OpenAPI
    # document. allauth.urls (server-rendered pages) is never mounted.
    path("_allauth/", include("allauth.headless.urls")),
]
