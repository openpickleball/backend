"""A dispute a member settles as voided tells the players (#566).

Defect: a member of the Event's verified Organizer who settles a
dispute through ``resolve_match_dispute`` with outcome ``voided`` voids
the match and tells nobody, while the same member's ``void_event_match``
of a disputed match tells every player. When ``resolve_dispute`` voids a
match for an Account, each participant whose Account is active gets the
void notice once. Made-up data only.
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
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.workflow import dispute_match, resolve_dispute, void_match
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind
from apps.players.models import Player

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


def _everyone(players: list[Player]) -> Counter[str]:
    return Counter(p.account.email for p in players)


def test_the_service_tells_every_active_player(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _disputed(players, event, member)
    gone = players[2].account
    gone.is_active = False
    gone.save(update_fields=["is_active"])
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        resolve_dispute(match, actor=member, outcome=MatchStatus.VOIDED, reason=REASON)

    active = Counter(p.account.email for p in players if p.account.pk != gone.pk)
    assert _voided_to() == active
    assert _voided_notified() == active


def test_the_api_tells_every_player(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _disputed(players, event, member)
    client = Client()
    client.force_login(member)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"/api/v1/matches/{match.public_code}/resolve-dispute",
            {"outcome": "voided", "reason": REASON},
            content_type="application/json",
        )

    assert response.status_code == 200, response.json()
    assert _voided_to() == _everyone(players)
    assert _voided_notified() == _everyone(players)


def test_a_confirmed_outcome_sends_no_void_notice(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _disputed(players, event, member)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        resolve_dispute(
            match, actor=member, outcome=MatchStatus.CONFIRMED, reason=REASON
        )

    assert _voided_to() == Counter()
    assert _voided_notified() == Counter()


def test_the_organizer_void_of_a_disputed_match_tells_each_player_once(
    players: list[Player],
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _disputed(players, event, member)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _voided_to() == _everyone(players)
    assert _voided_notified() == _everyone(players)
