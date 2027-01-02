# The validator apps.partners.oauth subclasses (issues #28 and #75). Only
# the methods it overrides or calls.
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
    def _extract_basic_auth(self, request: Any) -> str | None: ...
    def _authenticate_basic_auth(self, request: Any) -> bool: ...
    def _load_application(self, client_id: str, request: Any) -> Any | None: ...
    def _validate_resource_uris(self, request: Any, resources: list[str]) -> None: ...
    def _check_secret(self, provided_secret: Any, stored_secret: Any) -> bool: ...
    def _save_bearer_token(
        self, token: Any, request: Any, *args: Any, **kwargs: Any
    ) -> Any: ...
    def validate_bearer_token(
        self, token: str | None, scopes: list[str], request: Any
    ) -> bool: ...
    def _create_access_token(
        self, expires: Any, request: Any, token: Any, source_refresh_token: Any = None
    ) -> Any: ...
    def _create_refresh_token(
        self,
        request: Any,
        refresh_token_code: Any,
        access_token: Any,
        previous_refresh_token: Any,
    ) -> Any: ...
    def save_bearer_token(
        self, token: Any, request: Any, *args: Any, **kwargs: Any
    ) -> None: ...
    def client_authentication_required(
        self, request: Any, *args: Any, **kwargs: Any
    ) -> bool: ...
    def authenticate_client_id(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> bool: ...
    def validate_client_id(
        self, client_id: str, request: Any, *args: Any, **kwargs: Any
    ) -> bool: ...
    def validate_response_type(
        self,
        client_id: str,
        response_type: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool: ...
    def validate_code(
        self,
        client_id: str,
        code: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool: ...
    def validate_refresh_token(
        self,
        refresh_token: str,
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool: ...
