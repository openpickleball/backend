"""The Player create documents every answer it gives (#476 review).

When the Account already has a Player, ``create_my_player`` answers 404
(the Account was deactivated meanwhile) and 422 (a bad ``home_club``),
as PATCH does, so the OpenAPI document lists both.
"""

from typing import Any

from config.api import api


def _operation(operation_id: str) -> dict[str, Any]:
    schema = api.get_openapi_schema()
    for path in schema["paths"].values():
        for operation in path.values():
            if operation.get("operationId") == operation_id:
                return dict(operation)
    raise AssertionError(operation_id)


def test_create_my_player_lists_404_and_422() -> None:
    responses = {str(code) for code in _operation("create_my_player")["responses"]}

    assert "404" in responses
    assert "422" in responses
