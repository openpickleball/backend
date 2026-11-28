"""A batch release tells players only about the matches it released.

After a release, the recorded match notice lists only the matches that
run confirmed, one email per player, and no confirmation request goes
out again: not for matches the players confirmed themselves, not for
ones an earlier run released, and not for ones the run refused (#371,
ADR 0041). Made-up data only.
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
from apps.matches.models import Match, MatchFormat, SubmissionBatch
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES
from apps.matches.workflow import confirm_match, release_submission_batch
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up release reason."
ONE = "A match you played in was recorded on OPEN"


def test_a_release_notices_only_what_it_released(
    moderator: User, django_capture_on_commit_callbacks: Capture
) -> None:
    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    played = PlayerFactory.create(account=moderator)
    teams: list[list[Player]] = [
        [PlayerFactory.create() for _ in range(4)],
        [PlayerFactory.create() for _ in range(4)],
        [played, *(PlayerFactory.create() for _ in range(3))],
    ]
    matches: list[Match] = [
        record_match(
            format=MatchFormat.DOUBLES,
            team_a=team[:2],
            team_b=team[2:],
            games=WORKFLOW_GAMES,
            played_on=date(2026, 3, 1) + timedelta(days=day),
            submitted_by_user=member,
            event=event,
            submission_batch=batch,
            sequence=day,
        ).match
        for day, team in enumerate(teams)
    ]
    # The first one's players confirmed it themselves.
    confirm_match(matches[0], actor=teams[0][0].account)
    confirm_match(matches[0], actor=teams[0][2].account)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        result = release_submission_batch(batch, actor=moderator, reason=REASON)
    assert (result.released, result.skipped, result.refused) == (1, 1, 1)
    sent: dict[str, list[str]] = {}
    for message in mail.outbox:
        sent.setdefault(message.to[0], []).append(str(message.subject))
        assert matches[1].public_code in str(message.body)
    assert sent == {p.account.email: [ONE] for p in teams[1]}

    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        release_submission_batch(batch, actor=moderator, reason=REASON)
    assert mail.outbox == []
