# The oauthlib bridge PartnerAuth calls (apps.partners.auth, issue #27).
from typing import Any

from django.http import HttpRequest

class OAuthLibCore:
    def verify_request(
        self, request: HttpRequest, scopes: list[str]
    ) -> tuple[bool, Any]: ...

def get_oauthlib_core() -> OAuthLibCore: ...
