"""Helpers for the rating card tests. Made-up data only."""

from datetime import UTC, datetime
from typing import Any

from django.db import connection
from django.utils import timezone

from apps.embed.cards import card_token
from apps.matches.models import RatingFormat
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.tests.factories import linking_application
from apps.players.models import Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.tests.factories import make_state

THEMES = ("auto", "light", "dark")
SIZES = ("compact", "full")
UPDATED = datetime(2026, 12, 18, 9, 30, tzinfo=UTC)

# The one site of the app every helper here uses unless told otherwise.
ORIGIN = "https://club.example.org"
CARD_CLIENT_ID = "made-up-card-client"


def card_app() -> PartnerApplication:
    """The test's app that shows cards on ``ORIGIN``, made on first use:
    approved, also for Log in with OPEN, and holding ``ratings:read``."""
    found = PartnerApplication.objects.filter(client_id=CARD_CLIENT_ID).first()
    return found or linking_application(client_id=CARD_CLIENT_ID, card_origins=ORIGIN)


def path_of(token: str) -> str:
    return f"/embed/v2/cards/{token}"


def card_url(code: str, application: PartnerApplication | None = None) -> str:
    """A new signed card address for ``code``, from ``card_app()`` or
    ``application``."""
    return path_of(card_token((application or card_app()).client_id, code))


def link(
    player: Player,
    application: PartnerApplication | None = None,
    scope: str = "ratings:read",
) -> Player:
    """Link the app to the player with a Link Consent, as the consent page
    leaves it (a test shortcut)."""
    now = timezone.now()
    LinkConsent.objects.create(
        account=player.account,
        application=application or card_app(),
        scope=scope,
        first_granted_at=now,
        granted_at=now,
    )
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
    """An adult with a doubles rating who linked ``card_app()``."""
    player = link(PlayerFactory.create(**kwargs))
    # What the v1 card asked for, so its tests still mean something.
    PlayerPrivacy.objects.filter(player=player).update(public_card=True)
    add_rating(player)
    return player
