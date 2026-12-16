"""``match_teams_confirmed`` and what it does not send (#647, ADR 0024).

It is sent once, when a participant's confirmation completes both teams
on a confirmed self-reported match, and never otherwise. It is for the
rating update only: no webhook event follows it. Made-up data only.
"""

from typing import Any

import pytest
from django.db import transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    MatchType,
    Team,
)
from apps.matches.services import record_match
from apps.matches.signals import match_confirmed
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.factories import DoublesMatchFactory
from apps.matches.workflow import confirm_match
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.webhooks.models import WebhookEvent, WebhookEventType
from apps.webhooks.tests.factories import WebhookEndpointFactory

pytestmark = pytest.mark.django_db


def _content(players: list[Player]) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": WORKFLOW_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
    }


def _event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


def _member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


@pytest.fixture
def report(players: list[Player]) -> Match:
    """Team A reported and confirmed it; an Event member's exact duplicate
    confirmed it. Team B has not confirmed it."""
    reported = record_match(
        submitted_by_user=players[0].account, **_content(players)
    ).match
    confirm_match(reported, actor=players[0].account)
    event = _event()
    record_match(submitted_by_user=_member(event), event=event, **_content(players))
    reported.refresh_from_db()
    assert reported.status == MatchStatus.CONFIRMED
    assert reported.match_type == MatchType.SELF_REPORTED
    return reported


def test_it_is_sent_once_on_the_completing_confirmation(
    report: Match, players: list[Player], signals: SignalLog
) -> None:
    confirm_match(report, actor=players[2].account)

    assert signals.teams_confirmed == [report.pk]
    assert signals.confirmed == []


def test_a_repeat_and_a_teammate_send_nothing_more(
    report: Match, players: list[Player], signals: SignalLog
) -> None:
    confirm_match(report, actor=players[2].account)
    confirm_match(report, actor=players[2].account)
    confirm_match(report, actor=players[3].account)

    assert signals.teams_confirmed == [report.pk]


def test_a_confirmation_from_the_reporting_team_sends_nothing(
    report: Match, players: list[Player], signals: SignalLog
) -> None:
    confirm_match(report, actor=players[1].account)

    assert signals.teams_confirmed == []


def test_a_pending_match_confirmed_by_both_teams_sends_only_match_confirmed(
    pending: Match, players: list[Player], signals: SignalLog
) -> None:
    confirm_match(pending, actor=players[0].account)
    confirm_match(pending, actor=players[2].account)

    assert signals.confirmed == [pending.pk]
    assert signals.teams_confirmed == []


def test_a_confirmed_event_match_sends_nothing(
    players: list[Player], signals: SignalLog
) -> None:
    event = _event()
    match = record_match(
        submitted_by_user=_member(event), event=event, **_content(players)
    ).match
    signals.confirmed.clear()

    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)

    assert signals.teams_confirmed == []
    assert signals.confirmed == []


def test_the_completing_confirmation_writes_no_webhook_event(
    players: list[Player], signals: SignalLog
) -> None:
    # A match event goes only to the app that submitted the match, so the
    # match here is an older app row with no Event and the self-reported
    # type, and that app has an endpoint for every match event.
    application = approved_application()
    endpoint = WebhookEndpointFactory.create(
        application=application,
        events=[
            WebhookEventType.MATCH_CONFIRMED,
            WebhookEventType.MATCH_UPDATED,
            WebhookEventType.MATCH_DELETED,
        ],
    )
    match: Match = DoublesMatchFactory.create(
        by_application=True,
        submitted_by_application=application,
        participants=False,
        status=MatchStatus.CONFIRMED,
    )
    assert match.match_type == MatchType.SELF_REPORTED
    for index, player in enumerate(players):
        MatchParticipant.objects.create(
            match=match, player=player, team=Team.A if index < 2 else Team.B
        )
    confirm_match(match, actor=players[0].account)

    confirm_match(match, actor=players[2].account)

    assert signals.teams_confirmed == [match.pk]
    assert not WebhookEvent.objects.filter(endpoint=endpoint).exists()

    # The endpoint does hear match_confirmed for this match: the absence
    # above is the signal's doing, not the endpoint's.
    with transaction.atomic():
        sid = transaction.savepoint()
        match_confirmed.send(sender=Match, match=match)
        assert WebhookEvent.objects.filter(endpoint=endpoint).count() == 1
        transaction.savepoint_rollback(sid)
