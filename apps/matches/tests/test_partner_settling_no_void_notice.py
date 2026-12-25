"""A partner application's dispute settlement sends no void notice (#566).

The void notice goes to players when a member of the Event's verified
Organizer voids or corrects a match. A partner application that settles
a dispute on its own match, by correcting it or voiding it, keeps its
behavior from before #566: no void notice and no ``match_voided``
notification, even for a player its correction drops. Made-up data only.
"""

import json
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from django.test import Client

from apps.matches.models import Match, MatchStatus
from apps.matches.tests.test_partner_api import (
    MATCHES,
    PLAYED_ON,
    Scene,
    _headers,
    _scene,
)
from apps.matches.workflow import dispute_match
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up reason for a test."
VOIDED = "A match you played in was voided on OPEN"
GAMES = [{"team_a": 11, "team_b": 7}, {"team_a": 11, "team_b": 9}]


@pytest.fixture(autouse=True)
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


@pytest.fixture
def scene() -> Scene:
    return _scene()


def _disputed(scene: Scene) -> Match:
    p = scene.players
    response = scene.post(
        scene.payload(
            format="doubles",
            team_a=[{"code": p[0].public_code}, {"code": p[1].public_code}],
            team_b=[{"code": p[2].public_code}, {"code": p[3].public_code}],
            games=GAMES,
        )
    )
    assert response.status_code == 201, response.content
    match = Match.objects.get(public_code=response.json()["code"])
    return dispute_match(match, actor=p[0].account)


def _no_void_notice() -> None:
    assert [m for m in mail.outbox if m.subject == VOIDED] == []
    assert not Notification.objects.filter(kind=NotificationKind.MATCH_VOIDED).exists()


def test_a_partner_correction_that_drops_a_player_sends_no_void_notice(
    scene: Scene, django_capture_on_commit_callbacks: Capture
) -> None:
    match = _disputed(scene)
    p = scene.players
    body = {
        "played_on": PLAYED_ON.isoformat(),
        "format": "doubles",
        "team_a": [{"code": p[0].public_code}, {"code": p[1].public_code}],
        "team_b": [
            {"code": p[2].public_code},
            {"code": PlayerFactory.create().public_code},
        ],
        "games": GAMES,
        "reason": REASON,
    }
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        response = Client().patch(
            f"{MATCHES}/{match.public_code}",
            json.dumps(body),
            content_type="application/json",
            headers=_headers(scene.token()),
        )

    assert response.status_code == 200, response.content
    assert Match.objects.get(pk=match.pk).status == MatchStatus.VOIDED
    _no_void_notice()


def test_a_partner_void_of_a_disputed_match_sends_no_void_notice(
    scene: Scene, django_capture_on_commit_callbacks: Capture
) -> None:
    match = _disputed(scene)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        response = Client().delete(
            f"{MATCHES}/{match.public_code}",
            json.dumps({"reason": REASON}),
            content_type="application/json",
            headers=_headers(scene.token()),
        )

    assert response.status_code == 204, response.content
    assert Match.objects.get(pk=match.pk).status == MatchStatus.VOIDED
    _no_void_notice()
