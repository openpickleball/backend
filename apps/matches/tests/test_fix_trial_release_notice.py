"""Released trial matches send the recorded match notice (#371).

A released match counts without its players' confirmation, so they are
told, as for any match that counts that way (ADR 0041): one notice per
match outside a batch, one per player for a batch. Made-up data only.
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from django.core import mail

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, SubmissionBatch
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES
from apps.matches.workflow import release_organizer_matches, release_submission_batch
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up release reason."
ONE = "A match you played in was recorded on OPEN"
SEVERAL = "Matches you played in were recorded on OPEN"


def _setup(*, batched: bool) -> tuple[Any, list[Any], SubmissionBatch | None]:
    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    batch = (
        SubmissionBatch.objects.create(submitted_by_user=member, event=event)
        if batched
        else None
    )
    players = [PlayerFactory.create() for _ in range(4)]
    for day in range(2):
        record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=WORKFLOW_GAMES,
            played_on=date(2026, 3, 1) + timedelta(days=day),
            submitted_by_user=member,
            event=event,
            submission_batch=batch,
            sequence=day,
        )
    return organizer, players, batch


def _subjects() -> dict[str, list[str]]:
    sent: dict[str, list[str]] = {}
    for message in mail.outbox:
        sent.setdefault(message.to[0], []).append(str(message.subject))
    return sent


def test_each_released_match_tells_its_players(
    moderator: User, django_capture_on_commit_callbacks: Capture
) -> None:
    organizer, players, _batch = _setup(batched=False)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        release_organizer_matches(
            organizer, recorded_since=date(2026, 1, 1), actor=moderator, reason=REASON
        )
    assert _subjects() == {p.account.email: [ONE, ONE] for p in players}


def test_a_released_batch_tells_each_player_once(
    moderator: User, django_capture_on_commit_callbacks: Capture
) -> None:
    _organizer, players, batch = _setup(batched=True)
    assert batch is not None
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        release_submission_batch(batch, actor=moderator, reason=REASON)
    assert _subjects() == {p.account.email: [SEVERAL] for p in players}
