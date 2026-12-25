"""A player a dispute-settling correction drops gets the void notice (#566).

Defect: ``correct_disputed_match`` on a disputed match A+B vs C+D,
corrected by the Event's verified Organizer to A+B vs C+E, voided D's
match and told D nothing: the recorded notice of the correction goes only
to A, B, C, and E. When a member settles a dispute by correcting it,
each player of the old match the correction drops, whose Account is
active, gets the void notice. Made-up data only.
"""

from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches.models import Match, MatchFormat
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.workflow import dispute_match, edit_match
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up reason for a test."
VOIDED = "A match you played in was voided on OPEN"


@pytest.fixture(autouse=True)
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _disputed(players: list[Player], event: Event, member: User) -> Match:
    match = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
    ).match
    return dispute_match(match, actor=players[0].account)


def _voided_to() -> Counter[str]:
    return Counter(m.to[0] for m in mail.outbox if m.subject == VOIDED)


def _voided_notified() -> Counter[str]:
    return Counter(
        Notification.objects.filter(kind=NotificationKind.MATCH_VOIDED).values_list(
            "account__email", flat=True
        )
    )


def test_the_service_tells_the_dropped_player(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _disputed(players, event, member)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        edit_match(
            match,
            actor=member,
            reason=REASON,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=[players[2], PlayerFactory.create()],
            games=WORKFLOW_GAMES,
            played_on=WORKFLOW_PLAYED_ON,
        )

    dropped = players[3].account.email
    assert _voided_to() == Counter({dropped: 1})
    assert _voided_notified() == Counter({dropped: 1})


def test_the_api_tells_the_dropped_player(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _disputed(players, event, member)
    client = Client()
    client.force_login(member)
    mail.outbox.clear()
    body = {
        "format": "doubles",
        "team_a": [p.public_code for p in players[:2]],
        "team_b": [players[2].public_code, PlayerFactory.create().public_code],
        "games": [{"team_a": a, "team_b": b} for a, b in WORKFLOW_GAMES],
        "played_on": WORKFLOW_PLAYED_ON.isoformat(),
        "reason": REASON,
    }

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"/api/v1/matches/{match.public_code}/dispute-correction",
            body,
            content_type="application/json",
        )

    assert response.status_code == 200, response.json()
    dropped = players[3].account.email
    assert _voided_to() == Counter({dropped: 1})
    assert _voided_notified() == Counter({dropped: 1})


def test_a_settling_correction_keeping_every_player_sends_no_void_notice(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _disputed(players, event, member)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        edit_match(
            match,
            actor=member,
            reason=REASON,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 2), (11, 3)),
            played_on=WORKFLOW_PLAYED_ON,
        )

    assert _voided_to() == Counter()
