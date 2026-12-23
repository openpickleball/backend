"""Schemas of the rating card addresses (issue #717, ADR 0149)."""

from datetime import datetime
from typing import Annotated, Final

from ninja import Field, Schema
from pydantic import AfterValidator, ConfigDict
from pydantic_core import PydanticCustomError

from apps.public_ids.codes import CodeType, normalize

RATING_CARDS_MAX: Final = 100
CODE_MESSAGE: Final = "Enter a player's OPEN Code, such as P-XXXX-XXXX."


def _player_code(value: str) -> str:
    """The canonical form. Judged by its shape alone, never looked up."""
    code = normalize(value, CodeType.PLAYER)
    if code is None:
        raise PydanticCustomError("invalid", CODE_MESSAGE)
    return code


class RatingCardsIn(Schema):
    """The players to make card addresses for. No message repeats a value."""

    model_config = ConfigDict(extra="forbid")

    players: list[Annotated[str, AfterValidator(_player_code)]] = Field(
        min_length=1,
        max_length=RATING_CARDS_MAX,
        description=(
            f"The players' OPEN Codes, 1 to {RATING_CARDS_MAX}. A repeated code "
            "gets an address each time."
        ),
    )


class RatingCardOut(Schema):
    """One player's rating card for your application."""

    player: str = Field(description="The player's OPEN Code, in its standard form.")
    card: str = Field(
        description=(
            "The signed card token, for the `card` attribute of "
            "`<open-rating-card>`. Treat it as opaque text."
        )
    )
    url: str = Field(
        description=(
            "The card's address, for the `src` of an iframe. You may add "
            "`?theme=` (`auto`, `light`, or `dark`) and `size=` (`compact` or "
            "`full`)."
        )
    )


class RatingCardsOut(Schema):
    """The card addresses, in the order you sent the codes."""

    expires_at: datetime = Field(
        description="When these addresses stop showing a rating, one hour from now."
    )
    cards: list[RatingCardOut]
