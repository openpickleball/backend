"""Helpers for the rating card tests. Made-up data only."""

from datetime import UTC, datetime
from typing import Any

from django.db import connection

from apps.matches.models import RatingFormat
from apps.players.models import Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.tests.factories import make_state

THEMES = ("auto", "light", "dark")
SIZES = ("compact", "full")
UPDATED = datetime(2026, 12, 18, 9, 30, tzinfo=UTC)


def card_url(code: str) -> str:
    return f"/embed/v1/players/{code}/card"


def turn_card_on(player: Player) -> Player:
    """Turn the stored setting on past the age check (a test shortcut)."""
    PlayerPrivacy.objects.filter(player=player).update(public_card=True)
    return player


def add_rating(
    player: Player,
    rating_format: str = RatingFormat.DOUBLES,
    *,
    updated_at: datetime = UPDATED,
    **values: Any,
) -> RatingState:
    """A stored rating of ``player``, last updated at ``updated_at``."""
    state = make_state(player, rating_format=rating_format, **values)
    # ``auto_now`` sets the time on every save, and the manager refuses a
    # bulk change, so only raw SQL can pin it.
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE ratings_ratingstate SET updated_at = %s WHERE id = %s",
            [updated_at, state.pk],
        )
    state.refresh_from_db()
    return state


def shown_player(**kwargs: Any) -> Player:
    """An adult with the card on and a doubles rating."""
    player = turn_card_on(PlayerFactory.create(**kwargs))
    add_rating(player)
    return player
