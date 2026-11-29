# The scopes backend base class apps.partners.oauth subclasses (issue #28).
from typing import Any

class BaseScopes:
    def get_all_scopes(self) -> dict[str, str]: ...
    def get_available_scopes(
        self, application: Any = None, request: Any = None, *args: Any, **kwargs: Any
    ) -> list[str]: ...
    def get_default_scopes(
        self, application: Any = None, request: Any = None, *args: Any, **kwargs: Any
    ) -> list[str]: ...
