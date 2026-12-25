"""A direct match in a bulk batch gets no recorded match notice (#555).

Criterion 13: a direct match (no Event, from an application with direct
authority, ADR 0128) is recorded pending and gets no recorded match notice
(ADR 0041). A bulk batch's notices are sent by ``send_batch_notices`` after
the request, so a direct match its players confirm before that task runs
must still be left out, while an Event match in the same batch keeps its
notice. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.core import mail

from apps.events.models import Event
from apps.matches import notices
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
)
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import confirm_match
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]


def _record(
    application: PartnerApplication,
    players: list[Player],
    batch: SubmissionBatch,
    **kwargs: Any,
) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_application=application,
        submission_batch=batch,
        **kwargs,
    ).match


def test_a_confirmed_direct_match_in_a_batch_gets_no_recorded_notice(
    event: Event, django_capture_on_commit_callbacks: Capture
) -> None:
    application = direct_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    batch = SubmissionBatch.objects.create(submitted_by_application=application)
    direct_players = [PlayerFactory.create() for _ in range(4)]
    event_players = [PlayerFactory.create() for _ in range(4)]
    direct = _record(
        application, direct_players, batch, match_type=MatchType.TOURNAMENT
    )
    event_match = _record(application, event_players, batch, event=event)
    # One player on each team confirms the direct match before the
    # batch's notices are sent.
    for player in (direct_players[0], direct_players[2]):
        confirm_match(direct, actor=player.account)
    assert Match.objects.get(pk=direct.pk).status == MatchStatus.CONFIRMED
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        notices.send_batch_notices(batch.pk)

    bodies = "\n".join(str(message.body) for message in mail.outbox)
    recipients = {message.to[0] for message in mail.outbox}
    assert str(direct.public_code) not in bodies
    assert not recipients & {player.account.email for player in direct_players}
    assert str(event_match.public_code) in bodies
    assert recipients == {player.account.email for player in event_players}
