# django-oauth-toolkit's ninja auth class, which PartnerAuth subclasses
# (apps.partners.auth, issue #27).
from typing import Any

from django.http import HttpRequest
from ninja.security.http import HttpAuthBase

class HttpOAuth2(HttpAuthBase):
    openapi_scheme: str
    scopes: list[str]

    def __init__(self, *, scopes: list[str] | None = None) -> None: ...
    def __call__(self, request: HttpRequest) -> Any | None: ...
    def authenticate(self, request: HttpRequest, access_token: Any) -> Any | None: ...
