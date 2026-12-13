"""Account deletion removes the player's webhook events (#85, ADR 0135) and
the record of each try to send them (#86, ADR 0136). A rating event copies the player's rating, so it goes whether
the Player row is kept or not. Made-up data only.
"""

import pytest

from apps.accounts.deletion import delete_account
from apps.matches.models import Match, MatchFormat, Team
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.services import apply_rating
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import rating_summary
from apps.webhooks.models import WebhookDelivery, WebhookEvent, WebhookEventType
from apps.webhooks.tests.builders import endpoint_for, link_player
from apps.webhooks.tests.factories import WebhookDeliveryFactory, WebhookEventFactory

pytestmark = pytest.mark.django_db


def _rated(player: Player, match: Match) -> None:
    apply_rating(
        player=player,
        summary=rating_summary(player, rating_format="singles"),
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        delta=0.1,
    )


def test_a_kept_players_events_are_deleted_and_no_one_elses() -> None:
    application = approved_application()
    endpoint_for(application)
    match, players = saved_match(match_format=MatchFormat.SINGLES)
    [player], [opponent] = players[Team.A], players[Team.B]
    for linked in (player, opponent):
        link_player(application, linked)
        _rated(linked, match)
    assert WebhookEvent.objects.count() == 2
    for event in WebhookEvent.objects.all():
        WebhookDeliveryFactory.create(webhook_event=event)

    result = delete_account(player.account, actor=player.account)

    assert result.player_kept
    [left] = WebhookEvent.objects.all()
    assert left.player == opponent
    assert [tried.webhook_event for tried in WebhookDelivery.objects.all()] == [left]


def test_a_player_nothing_else_protects_is_deleted_with_its_events() -> None:
    player = PlayerFactory.create()
    event = WebhookEventFactory.create(
        event_type=WebhookEventType.RATING_UPDATED, player=player, match=None
    )
    WebhookDeliveryFactory.create(webhook_event=event)

    delete_account(player.account, actor=player.account)

    assert not Player.objects.filter(pk=player.pk).exists()
    assert WebhookEvent.objects.count() == 0
    assert WebhookDelivery.objects.count() == 0
