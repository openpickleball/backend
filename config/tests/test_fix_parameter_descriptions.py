"""A parameter in the OpenAPI document shows its own field's text (#730).

ninja puts the enum's definition in place of a required enum field, so the
reference showed the enum's docstring, which is written for contributors.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from config.api import api

BODY_SOURCES = {"body", "form", "file"}


def _fields(model: type[BaseModel]) -> Iterator[tuple[str, FieldInfo]]:
    """Each field a client sends, with those of a nested query schema."""
    for name, field in model.model_fields.items():
        nested = field.annotation
        if isinstance(nested, type) and issubclass(nested, BaseModel):
            yield from _fields(nested)
        else:
            yield field.alias or name, field


def _described_fields() -> dict[tuple[str, str, str], str]:
    """The text of every parameter field that has one, by operation id,
    place, and name."""
    return {
        (str(operation.operation_id), model.__ninja_param_source__, name): (
            field.description
        )
        for router in api._get_bound_routers()
        for path_view in router.path_operations.values()
        for operation in path_view.operations
        if operation.include_in_schema
        for model in operation.models
        if model.__ninja_param_source__ not in BODY_SOURCES
        for name, field in _fields(model)
        if field.description is not None
    }


def _documented() -> dict[tuple[str, str, str], dict[str, Any]]:
    return {
        (operation["operationId"], parameter["in"], parameter["name"]): parameter
        for path_item in api.get_openapi_schema()["paths"].values()
        for operation in path_item.values()
        for parameter in operation["parameters"]
    }


def test_every_parameter_shows_its_own_fields_description() -> None:
    documented = _documented()
    wrong = {
        key: documented[key].get("description")
        for key, text in _described_fields().items()
        if documented[key].get("description") != text
        or documented[key]["schema"].get("description") != text
    }

    assert wrong == {}


@pytest.mark.parametrize(
    "key",
    [
        ("get_my_insights", "query", "format"),
        ("get_match_prediction", "query", "format"),
        ("get_rating_simulation", "query", "format"),
        ("get_rating_simulation", "query", "match_type"),
        ("list_rankings", "query", "rating_format"),
    ],
)
def test_a_required_enum_parameter_is_checked(key: tuple[str, str, str]) -> None:
    """Those that would show the enum's docstring are among those compared."""
    assert key in _described_fields()
