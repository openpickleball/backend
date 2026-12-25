"""A player an Organizer's correction drops gets the void notice (#566).

Defect: ``correct_event_match`` on a confirmed match A+B vs C+D, corrected
to A+B vs C+E, voided D's counted match and told D nothing: the recorded
notice of the correction goes only to A, B, C, and E. On the organizer
path, each participant of the old match whose Player is not in the
correction, and whose Account is active, gets the void notice. Made-up
data only.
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
from apps.matches.workflow import edit_match
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up reason for a test."
VOIDED = "A match you played in was voided on OPEN"
RECORDED = "A match you played in was recorded on OPEN"


@pytest.fixture(autouse=True)
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _record(players: list[Player], event: Event, member: User) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
    ).match


def _sent(subject: str) -> Counter[str]:
    return Counter(m.to[0] for m in mail.outbox if m.subject == subject)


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
    match = _record(players, event, member)
    newcomer = PlayerFactory.create()
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        edit_match(
            match,
            actor=member,
            reason=REASON,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=[players[2], newcomer],
            games=WORKFLOW_GAMES,
            played_on=WORKFLOW_PLAYED_ON,
            as_organizer=True,
        )

    dropped = players[3].account.email
    assert _sent(VOIDED) == Counter({dropped: 1})
    assert _voided_notified() == Counter({dropped: 1})
    assert dropped not in _sent(RECORDED)


def test_an_inactive_dropped_player_gets_nothing(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _record(players, event, member)
    gone = players[3].account
    gone.is_active = False
    gone.save(update_fields=["is_active"])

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
            as_organizer=True,
        )

    assert _sent(VOIDED) == Counter()
    assert _voided_notified() == Counter()


def test_a_correction_keeping_every_player_sends_no_void_notice(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _record(players, event, member)

    with django_capture_on_commit_callbacks(execute=True):
        edit_match(
            match,
            actor=member,
            reason=REASON,
            format=MatchFormat.DOUBLES,
            team_a=players[2:],
            team_b=players[:2],
            games=((11, 2), (11, 3)),
            played_on=WORKFLOW_PLAYED_ON,
            as_organizer=True,
        )

    assert _sent(VOIDED) == Counter()


def test_the_api_tells_the_dropped_player(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _record(players, event, member)
    newcomer = PlayerFactory.create()
    client = Client()
    client.force_login(member)
    mail.outbox.clear()
    body = {
        "format": "doubles",
        "team_a": [p.public_code for p in players[:2]],
        "team_b": [players[2].public_code, newcomer.public_code],
        "games": [{"team_a": a, "team_b": b} for a, b in WORKFLOW_GAMES],
        "played_on": WORKFLOW_PLAYED_ON.isoformat(),
        "reason": REASON,
    }

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"/api/v1/organizer/matches/{match.public_code}/correction",
            body,
            content_type="application/json",
        )

    assert response.status_code == 200, response.json()
    dropped = players[3].account.email
    assert _sent(VOIDED) == Counter({dropped: 1})
    assert _voided_notified() == Counter({dropped: 1})
    recorded = set(_sent(RECORDED))
    assert recorded == {p.account.email for p in [*players[:3], newcomer]}
