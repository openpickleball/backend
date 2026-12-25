"""Request and response bodies for the interim platform player ID links
(#82). No field carries a row id; the application is named by its
``client_id``, the Player by its OPEN Code."""

import unicodedata
from datetime import datetime
from typing import Annotated

from ninja import Schema
from pydantic import AfterValidator, Field
from pydantic_core import PydanticCustomError

from apps.matches.submission_format import PlatformPlayerId
from apps.platform_links.models import LinkSource

CLIENT_ID_MAX = 100


def _client_id(value: str) -> str:
    """Refuse a control character or lone surrogate (Postgres refuses a NUL
    in text, which would be a 500). No message repeats the value."""
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in value):
        raise PydanticCustomError(
            "invalid", "The client ID has a character not allowed."
        )
    return value


ClientId = Annotated[
    str,
    Field(min_length=1, max_length=CLIENT_ID_MAX),
    AfterValidator(_client_id),
]


class PlatformPlayerLinkIn(Schema):
    """A new link: the application's ``client_id``, its own ID for the
    player, and the Player's OPEN Code."""

    application: ClientId
    platform_player_id: PlatformPlayerId
    player: str = Field(max_length=64)


class PlatformPlayerLinkRefIn(Schema):
    """Names one of the Organizer's links, by the application's
    ``client_id``; the Player is in the path."""

    application: ClientId


class PlatformPlayerLinkConfirmIn(Schema):
    """Names one of the Organizer's links to confirm: the application's
    ``client_id`` and the platform player ID the member checked. The
    Player is in the path. A link with another ID is not confirmed."""

    application: ClientId
    platform_player_id: PlatformPlayerId


class PlatformPlayerLinkOut(Schema):
    """One of the Organizer's links. It counts for a submission only once
    ``confirmed`` is true, and only while ``superseded`` is false."""

    application: str = Field(description="The application's client_id.")
    player: str = Field(description="The Player's OPEN Code.")
    platform_player_id: str
    source: LinkSource
    confirmed: bool
    confirmed_at: datetime | None
    created_at: datetime
    superseded: bool = Field(
        description=(
            "True once the player linked this platform player ID to their own"
            " OPEN account through Log in with OPEN and it names another"
            " player. The link is kept for review but no longer counts."
        )
    )
