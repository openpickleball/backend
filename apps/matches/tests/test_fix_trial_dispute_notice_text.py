"""A dispute notice never says the trial Organizer can settle it (#371).

During the trial, and for a trial match afterwards, the Organizer cannot
settle a dispute (``settles_dispute``), so the players' notice must not
say it can. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.core import mail
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.workflow import dispute_match
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
SETTLES = "The event's organizer can settle it."


def _disputed_notice(capture: Capture, *, trial: bool, end_after: bool) -> str:
    organizer = verified_organizer(trial=trial)
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    players = [PlayerFactory.create() for _ in range(4)]
    match = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
    ).match
    if end_after:
        organizer.trial_ended_at = timezone.now()
        organizer.save(update_fields=["trial_ended_at"])
    mail.outbox.clear()
    with capture(execute=True):
        dispute_match(match, actor=players[0].account)
    [notice] = [m for m in mail.outbox if m.to == [players[2].account.email]]
    return str(notice.body)


def test_a_trial_matchs_notice_does_not_offer_the_organizer(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    body = _disputed_notice(
        django_capture_on_commit_callbacks, trial=True, end_after=False
    )
    assert SETTLES not in body


def test_a_trial_match_after_the_trial_does_not_offer_the_organizer(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    body = _disputed_notice(
        django_capture_on_commit_callbacks, trial=True, end_after=True
    )
    assert SETTLES not in body


def test_a_trusted_organizers_match_still_offers_it(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    body = _disputed_notice(
        django_capture_on_commit_callbacks, trial=False, end_after=False
    )
    assert SETTLES in body
