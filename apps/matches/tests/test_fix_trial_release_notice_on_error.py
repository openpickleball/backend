"""A release that stops on an error still tells players what it released.

Each match is released in its own transaction, so a match released
before an unexpected error stays confirmed, and a rerun skips it. Its
players must still get the release notice (#371, ADR 0041), and the
error must still propagate. Made-up data only.
"""

from datetime import date, timedelta
from typing import Any
from unittest import mock

import pytest
from django.db import OperationalError

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches import workflow
from apps.matches.models import Match, MatchFormat, MatchStatus, SubmissionBatch
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def test_an_error_partway_still_schedules_the_released_matches_notice(
    moderator: User,
) -> None:
    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    matches: list[Match] = []
    for day in range(2):
        players = [PlayerFactory.create() for _ in range(4)]
        matches.append(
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
            ).match
        )
    real = workflow._release_as_moderator

    def release(match: Match, **kwargs: Any) -> None:
        if match.pk == matches[1].pk:
            raise OperationalError("made-up")
        real(match, **kwargs)

    with (
        mock.patch.object(workflow, "_release_as_moderator", release),
        mock.patch.object(workflow, "schedule_release_notices") as scheduled,
        pytest.raises(OperationalError),
    ):
        workflow.release_submission_batch(batch, actor=moderator, reason="Made-up.")
    matches[0].refresh_from_db()
    assert matches[0].status == MatchStatus.CONFIRMED
    scheduled.assert_called_once_with([matches[0].pk])
