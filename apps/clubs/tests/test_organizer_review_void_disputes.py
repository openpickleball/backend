"""The moderator review counts disputes of an Organizer's own voids (#586).

They are counted apart from ordinary disputes, so a member who keeps
voiding results its players contest shows. Made-up data only.
"""

from datetime import date, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.clubs.reports import organizer_review
from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match
from apps.matches.tests.void_dispute_builders import (
    REASON,
    age_disputes,
    event_match,
    member_of,
    organizer_void,
)
from apps.matches.workflow import (
    correct_voided_match,
    dispute_void,
    expire_disputes_and_holds,
    restore_voided_match,
    uphold_void,
    withdraw_void_dispute,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

DAY = date(2026, 6, 1)


def _event() -> Event:
    # It ends today, so its matches may still be voided.
    event: Event = EventFactory.create(
        organizer=verified_organizer(),
        start_date=DAY,
        end_date=timezone.now().date(),
    )
    return event


def _disputed(event: Event, member: User) -> tuple[Match, list[Player]]:
    players = [PlayerFactory.create() for _ in range(4)]
    match = organizer_void(event_match(event, players, member), member)
    return dispute_void(match, actor=players[0].account), players


def test_the_review_counts_each_end_of_a_void_dispute() -> None:
    event, elsewhere = _event(), _event()
    member = member_of(event)
    _disputed(elsewhere, member_of(elsewhere))

    upheld, players = _disputed(event, member)
    dispute_void(upheld, actor=players[1].account)
    uphold_void(upheld, actor=member, reason=REASON)
    restored, _ = _disputed(event, member)
    restore_voided_match(restored, actor=member, reason=REASON)
    corrected, players = _disputed(event, member)
    correct_voided_match(
        corrected,
        actor=member,
        reason=REASON,
        format="doubles",
        team_a=players[:2],
        team_b=players[2:],
        games=((11, 1), (11, 2)),
        played_on=DAY,
    )
    withdrawn, players = _disputed(event, member)
    withdraw_void_dispute(withdrawn, actor=players[0].account)
    expired, _ = _disputed(event, member)
    age_disputes(expired, timezone.now() - timedelta(days=31))
    assert expire_disputes_and_holds() == 1

    review = organizer_review(event.organizer)

    assert (
        review.void_disputes_opened,
        review.void_disputes_withdrawn,
        review.void_disputes_upheld,
        review.void_disputes_reversed,
        review.void_disputes_expired,
    ) == (6, 1, 1, 2, 1)
    assert (
        review.disputes_opened,
        review.disputes_withdrawn,
        review.disputes_confirmed,
        review.disputes_voided,
        review.disputes_expired,
    ) == (0, 0, 0, 0, 0)
