"""A waiting rating event stops naming a match its application may no
longer read (#85, ADR 0135).

The event itself still goes: the player's own link lasts, so the rating
change is the application's to know. Made-up data only.
"""

from collections.abc import Callable

import pytest

from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, Team
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.services import apply_rating
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import rating_summary
from apps.webhooks import tasks
from apps.webhooks.models import WebhookEvent, WebhookEventType
from apps.webhooks.tests.builders import endpoint_for, link_player, organizer_link

pytestmark = pytest.mark.django_db


def _remove_grant(application: PartnerApplication) -> None:
    OrganizerApplicationGrant.objects.filter(application=application).delete()


def _read_only(application: PartnerApplication) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(
        scope_set=ScopeSet.READ_ONLY
    )


@pytest.mark.parametrize("end", [_remove_grant, _read_only])
def test_a_waiting_rating_event_forgets_a_match_no_longer_readable(
    end: Callable[[PartnerApplication], None],
) -> None:
    player = PlayerFactory.create()
    parties = organizer_link(player)
    application = parties.application
    link_player(application, player)
    endpoint_for(application, WebhookEventType.RATING_UPDATED)
    event = EventFactory.create(organizer=parties.organizer)
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
        event=event,
        played_on=event.start_date,
        submitted_by_user=None,
        submitted_by_application=application,
    )
    apply_rating(
        player=player,
        summary=rating_summary(player, rating_format="singles"),
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        delta=0.1,
    )
    waiting = WebhookEvent.objects.get()
    assert waiting.payload["data"]["match"] == match.public_code

    end(application)
    tasks.deliver_event(waiting.pk)

    after = WebhookEvent.objects.get()
    expected = {**waiting.payload, "data": {**waiting.payload["data"], "match": None}}
    assert after.payload == expected
