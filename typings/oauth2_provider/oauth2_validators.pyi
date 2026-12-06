# The validator apps.partners.oauth subclasses (issue #28). Only the
# methods it overrides or calls.
from typing import Any

def authenticate(request: Any = None, **credentials: Any) -> Any: ...

class OAuth2Validator:
    def validate_grant_type(
        self,
        client_id: str,
        grant_type: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool: ...
    def validate_user(
        self,
        username: str,
        password: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool: ...
    def validate_scopes(
        self,
        client_id: str,
        scopes: list[str],
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool: ...
    def get_default_scopes(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> list[str]: ...
    def get_original_scopes(
        self, refresh_token: str, request: Any, *args: Any, **kwargs: Any
    ) -> str | list[str]: ...
    def authenticate_client(self, request: Any, *args: Any, **kwargs: Any) -> bool: ...
    def _check_secret(self, provided_secret: Any, stored_secret: Any) -> bool: ...
    def _save_bearer_token(
        self, token: Any, request: Any, *args: Any, **kwargs: Any
    ) -> Any: ...
