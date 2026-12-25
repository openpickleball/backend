"""The API's request and response schemas for webhook endpoints (#84).

An endpoint is named by its OPEN Code, never a row id. Only the answers
to the create and to a rotation hold a signing secret
(``WebhookEndpointSecretOut``). Validation messages are fixed text and
never repeat a submitted value, and the URL and the secret are left out of
each schema's ``repr``. Unknown keys are ignored, as in every partner
body.
"""

from datetime import datetime
from typing import Annotated, Any, Final
from uuid import UUID

from ninja import Field, Schema
from pydantic import BeforeValidator, WithJsonSchema
from pydantic_core import PydanticCustomError

from apps.webhooks.models import WebhookEndpoint, WebhookEvent, WebhookEventType
from apps.webhooks.services import (
    INVALID_URL_MESSAGE,
    URL_MAX_LENGTH,
    IssuedSecret,
    previous_secret_ends_at,
)

_EVENTS_LIST: Final = "Give the events as a list."
_EVENTS_EMPTY: Final = "Name at least one event."
_EVENTS_UNKNOWN: Final = "Name only events OPEN has."
_EVENTS_TWICE: Final = "Name each event once."
_TYPE_UNKNOWN: Final = "Name one event OPEN has."
_ACTIVE: Final = "Give true or false."


def _url(value: object) -> str:
    """Text of an allowed length. The service checks the rest, after it
    found the endpoint, and answers a refusal with the same code and text."""
    if not isinstance(value, str) or not 0 < len(value) <= URL_MAX_LENGTH:
        raise PydanticCustomError("webhook_url", INVALID_URL_MESSAGE)
    return value


def _events(value: object) -> list[WebhookEventType]:
    if not isinstance(value, list):
        raise PydanticCustomError("invalid", _EVENTS_LIST)
    if not value:
        raise PydanticCustomError("too_short", _EVENTS_EMPTY)
    if any(item not in WebhookEventType.values for item in value):
        raise PydanticCustomError("invalid_choice", _EVENTS_UNKNOWN)
    if len(set(value)) != len(value):
        raise PydanticCustomError("invalid", _EVENTS_TWICE)
    return [WebhookEventType(item) for item in value]


def _active(value: object) -> bool:
    if not isinstance(value, bool):
        raise PydanticCustomError("invalid", _ACTIVE)
    return value


def _type(value: object) -> WebhookEventType:
    if not isinstance(value, str) or value not in WebhookEventType.values:
        raise PydanticCustomError("invalid_choice", _TYPE_UNKNOWN)
    return WebhookEventType(value)


_URL_SCHEMA: Final[dict[str, Any]] = {
    "type": "string",
    "format": "uri",
    "maxLength": URL_MAX_LENGTH,
    "examples": ["https://hooks.example.com/open"],
    "description": (
        "A public https URL on port 443, with no user name, password, or "
        "#fragment, whose name resolves to public addresses only. Only the "
        "partner sandbox also takes `http://host.docker.internal:<port>`, with "
        "a port from 1024 to 65535."
    ),
}
_EVENTS_SCHEMA: Final[dict[str, Any]] = {
    "type": "array",
    "items": {"type": "string", "enum": WebhookEventType.values},
    "minItems": 1,
    "uniqueItems": True,
    "description": "The events the endpoint is for, each named once.",
}
_TYPE_SCHEMA: Final[dict[str, Any]] = {
    "type": "string",
    "enum": WebhookEventType.values,
    "description": "The event to send. The endpoint must have asked for it.",
}
_ACTIVE_SCHEMA: Final[dict[str, Any]] = {
    "type": "boolean",
    "description": "False turns the endpoint off and true turns it on again.",
}


class WebhookEndpointCreateIn(Schema):
    """A new webhook endpoint."""

    url: Annotated[str, BeforeValidator(_url), WithJsonSchema(_URL_SCHEMA)] = Field(
        repr=False
    )
    events: Annotated[
        list[WebhookEventType], BeforeValidator(_events), WithJsonSchema(_EVENTS_SCHEMA)
    ]


class WebhookEndpointUpdateIn(Schema):
    """What to change. A field left out keeps its value; a null is
    refused."""

    # None only when left out: the validators refuse a null.
    url: Annotated[str | None, BeforeValidator(_url), WithJsonSchema(_URL_SCHEMA)] = (
        Field(default_factory=lambda: None, repr=False)
    )
    events: Annotated[
        list[WebhookEventType] | None,
        BeforeValidator(_events),
        WithJsonSchema(_EVENTS_SCHEMA),
    ] = Field(default_factory=lambda: None)
    active: Annotated[
        bool | None, BeforeValidator(_active), WithJsonSchema(_ACTIVE_SCHEMA)
    ] = Field(default_factory=lambda: None)


class WebhookEndpointOut(Schema):
    """One of your application's webhook endpoints. Never its signing
    secret."""

    code: str = Field(description="The endpoint's OPEN Code.")
    url: str = Field(repr=False)
    events: list[WebhookEventType]
    active: bool = Field(description="False while the endpoint is off.")
    created_at: datetime
    disabled_at: datetime | None = Field(
        description="When the endpoint was turned off, or null while it is on."
    )
    disabled_by_open: bool = Field(
        description=(
            "True while the endpoint is off because OPEN turned it off, after "
            "it kept failing. Turn it on again with `active` true."
        )
    )
    previous_secret_expires_at: datetime | None = Field(
        description=(
            "When the signing secret the latest rotation replaced stops being "
            "valid, or null when it already has or there is none."
        )
    )


class WebhookEndpointSecretOut(WebhookEndpointOut):
    """An endpoint with its new signing secret, shown only here, once.
    Store it now: OPEN never shows it again."""

    secret: str = Field(
        repr=False,
        description="The signing secret, shown once: `whsec_` and standard base64.",
    )


class WebhookTestEventIn(Schema):
    """Which test event to send."""

    type: Annotated[
        WebhookEventType, BeforeValidator(_type), WithJsonSchema(_TYPE_SCHEMA)
    ]


class WebhookTestEventOut(Schema):
    """The test event OPEN is about to send."""

    id: UUID = Field(
        description="The event's ID: `id` in the body and `webhook-id` in the headers."
    )
    type: WebhookEventType
    created_at: datetime


def sent_test_event_out(event: WebhookEvent) -> WebhookTestEventOut:
    """The answer for a queued Webhook Test Event."""
    return WebhookTestEventOut(
        id=event.event_id,
        type=WebhookEventType(event.event_type),
        created_at=event.created_at,
    )


def endpoint_out(endpoint: WebhookEndpoint) -> WebhookEndpointOut:
    """The answer for ``endpoint``, with no secret."""
    return WebhookEndpointOut(**_fields(endpoint))


def secret_out(issued: IssuedSecret) -> WebhookEndpointSecretOut:
    """The create's or the rotation's answer, with the secret once."""
    return WebhookEndpointSecretOut(**_fields(issued.endpoint), secret=issued.secret)


def _fields(endpoint: WebhookEndpoint) -> dict[str, Any]:
    return {
        "code": endpoint.public_code,
        "url": endpoint.url,
        "events": endpoint.events,
        "active": endpoint.is_active,
        "created_at": endpoint.created_at,
        "disabled_at": endpoint.disabled_at,
        "disabled_by_open": endpoint.is_off_by_open,
        "previous_secret_expires_at": previous_secret_ends_at(endpoint),
    }
