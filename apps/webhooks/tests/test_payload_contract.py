"""The webhook payloads are in the partner contract (#916, ADR 0121).

The `partner-contract` check compares the OpenAPI document, and webhook
bodies are not in it. This test holds them instead. A promised field that
is removed or renamed, or that changes type, fails here. A new field, a
new enum value, and a new event type pass, as ADR 0121 allows them.
"""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel

from apps.matches.models import MatchStatus
from apps.ratings.stats import SHARED_KEYS
from apps.webhooks.models import WebhookEventType
from apps.webhooks.payloads import (
    PAYLOAD_VERSION,
    MatchData,
    MatchUpdatedData,
    RatingUpdatedData,
    event_payload,
)
from apps.webhooks.sample_events import sample_data

Shape = dict[str, Any]

STRING: Shape = {"type": "string"}
BOOLEAN: Shape = {"type": "boolean"}
NUMBER: Shape = {"type": "number"}
NULL: Shape = {"type": "null"}
TIME: Shape = {"type": "string", "format": "date-time"}
LEVEL: Shape = {"type": "string", "enum": ["new", "building", "reliable"]}


def _or_null(shape: Shape) -> Shape:
    return {"anyOf": [shape, NULL]}


MATCH_FIELDS: dict[str, Shape] = {
    "match": STRING,
    "external_id": STRING,
    "status": STRING,
}
# The fields version 2 promises. To change or remove one, raise
# ``PAYLOAD_VERSION`` and keep sending the old version (ADR 0121).
PROMISED: dict[type[BaseModel], dict[str, Shape]] = {
    RatingUpdatedData: {
        "player": STRING,
        "rating_format": STRING,
        "old_rating": _or_null(NUMBER),
        "old_reliability": _or_null(NUMBER),
        "rating": _or_null(NUMBER),
        "reliability": _or_null(NUMBER),
        "reliability_level": _or_null(LEVEL),
        "provisional": _or_null(BOOLEAN),
        "established": _or_null(BOOLEAN),
        "official": BOOLEAN,
        # Not a constant: it turns false once OPEN ratings are live.
        "demonstration": BOOLEAN,
        "spec_version": STRING,
        "updated_at": TIME,
        "match": _or_null(STRING),
    },
    MatchData: MATCH_FIELDS,
    MatchUpdatedData: {
        **MATCH_FIELDS,
        "correction": _or_null(STRING),
        "correction_status": _or_null(STRING),
    },
}
# The values of the plain string fields, which the models do not name:
# ``status`` and ``correction_status``, then ``rating_format``.
MATCH_STATUSES = {"pending", "confirmed", "disputed", "voided"}
RATING_FORMATS = {"singles", "doubles"}
SENT_WITH: dict[str, type[BaseModel]] = {
    "rating.updated": RatingUpdatedData,
    "match.confirmed": MatchData,
    "match.updated": MatchUpdatedData,
    "match.deleted": MatchData,
}


def _plain(node: Any, definitions: dict[str, Any]) -> Any:
    """``node`` with each ``$ref`` resolved and no title or description."""
    if isinstance(node, list):
        return [_plain(item, definitions) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return _plain(definitions[node["$ref"].rsplit("/", 1)[-1]], definitions)
    return {
        key: _plain(value, definitions)
        for key, value in node.items()
        if key not in ("title", "description")
    }


def _without_new_values(sent: Any, promised: Any) -> Any:
    """``sent`` with only the enum values that ``promised`` names."""
    if isinstance(sent, list) and isinstance(promised, list):
        if len(sent) != len(promised):
            return sent
        return [_without_new_values(*pair) for pair in zip(sent, promised, strict=True)]
    if isinstance(sent, dict) and isinstance(promised, dict):
        return {
            key: [item for item in value if item in promised["enum"]]
            if key == "enum" and "enum" in promised
            else _without_new_values(value, promised.get(key))
            for key, value in sent.items()
        }
    return sent


def _broken(model: type[BaseModel], promised: dict[str, Shape]) -> list[str]:
    """What ``model`` no longer keeps of the ``promised`` fields."""
    schema = model.model_json_schema(mode="serialization")
    sent = _plain(schema["properties"], schema.get("$defs", {}))
    problems = []
    for name, shape in promised.items():
        if name not in sent:
            problems.append(f"{name} is gone")
        elif _without_new_values(sent[name], shape) != shape:
            problems.append(f"{name} was {shape} and is now {sent[name]}")
    return problems


@pytest.mark.parametrize("model", PROMISED, ids=lambda model: model.__name__)
def test_a_payload_keeps_every_promised_field(model: type[BaseModel]) -> None:
    broken = _broken(model, PROMISED[model])

    assert not broken, (
        f"{model.__name__} breaks the partner contract (ADR 0121): "
        f"{'; '.join(broken)}. Raise PAYLOAD_VERSION, and keep sending the "
        "old version for at least six months."
    )


def test_the_payload_version_is_the_promised_one() -> None:
    assert PAYLOAD_VERSION == 2


def test_every_promised_event_type_still_exists() -> None:
    assert set(SENT_WITH) <= set(WebhookEventType.values)


def test_every_promised_value_of_a_string_field_still_exists() -> None:
    assert set(MatchStatus.values) >= MATCH_STATUSES
    # The formats a rating event is sent for (``apps.webhooks.outbox``).
    assert set(SHARED_KEYS) >= RATING_FORMATS


@pytest.mark.parametrize("event_type", SENT_WITH)
def test_an_event_keeps_its_envelope_and_its_data(event_type: str) -> None:
    data = sample_data(WebhookEventType(event_type))

    body = event_payload(
        UUID("0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a11"),
        WebhookEventType(event_type),
        datetime(2026, 6, 1, 12, 0, 0, 123456, tzinfo=UTC),
        data,
    )

    assert type(data) is SENT_WITH[event_type]
    sent = json.loads(json.dumps(body))
    assert sent["id"] == "0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a11"
    assert sent["type"] == event_type
    assert sent["version"] == 2
    assert sent["created_at"] == "2026-06-01T12:00:00.123Z"
    assert set(PROMISED[type(data)]) <= set(sent["data"])


# The check itself -----------------------------------------------------------


def test_a_new_field_and_a_new_enum_value_break_nothing() -> None:
    class WithANewField(RatingUpdatedData):
        surface: str | None

    fewer_levels: Shape = {"type": "string", "enum": ["new", "building"]}

    assert _broken(WithANewField, PROMISED[RatingUpdatedData]) == []
    assert (
        _broken(RatingUpdatedData, {"reliability_level": _or_null(fewer_levels)}) == []
    )


def test_a_removed_a_renamed_and_a_retyped_field_are_found() -> None:
    class Changed(BaseModel):
        match_code: str
        external_id: int

    broken = _broken(Changed, PROMISED[MatchData])

    assert broken == [
        "match is gone",
        "external_id was {'type': 'string'} and is now {'type': 'integer'}",
        "status is gone",
    ]


def test_a_removed_enum_value_is_found() -> None:
    more_levels: Shape = {"type": "string", "enum": [*LEVEL["enum"], "made_up"]}

    [problem] = _broken(RatingUpdatedData, {"reliability_level": _or_null(more_levels)})

    assert problem.startswith("reliability_level was ")
